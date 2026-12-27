"""OAR Turns preserve the planned session and admitted execution deadline."""
from __future__ import annotations

import json

import pytest

from loopx.control_plane.turn_driver.host_failure import BuiltInHostError
from loopx.control_plane.turn_driver.oar_turn_host import run_oar_turn_host
from loopx.control_plane.turn_driver.session_recovery import native_session_digest
from loopx.hosts.oar_client import OarHostError, OarSessionClient
from tests.test_dsh_goal_mode import _signed_request


class NativeClient:
    def __init__(self):
        self.open_id = "original"
        self.result_id = "original"
        self.sessions = []
        self.prompts = []
        self.closed = []
        self.outcome = {"kind": "ended", "outcome": {"kind": "completed"}}

    def open_session(self, params, **kwargs):
        self.sessions.append(params)
        return {"session_key": "fixture", "native_session_id": self.open_id}

    def prompt_stream(self, params, **kwargs):
        self.prompts.append((params, kwargs))
        if isinstance(self.outcome, Exception):
            raise self.outcome
        return {**self.outcome, "native_session_id": self.result_id,
                "text": json.dumps({"result_kind": "wait", "summary": "Waiting."})}

    def close_session(self, key):
        self.closed.append(key)


@pytest.fixture
def turn(tmp_path):
    client = NativeClient()

    def run(session=None, **kwargs):
        request = _signed_request(todo_id="todo_continuity")
        request["session"].update(session or {})
        return run_oar_turn_host(request, runtime_id="scripted", runtime_root=tmp_path,
                                 project=tmp_path, oar_client=client, **kwargs)

    return client, run


@pytest.mark.parametrize("replacement", [None, "other-session"])
def test_resume_requires_native_identity_before_prompt(turn, tmp_path, replacement):
    client, run = turn
    run()
    saved = next(tmp_path.glob("goals/*/turn-sessions/*.oar-scripted.json"))
    previous = saved.read_bytes()
    client.open_id = replacement
    with pytest.raises(BuiltInHostError) as failure:
        run({"action": "resume"})
    assert failure.value.failure_kind == "contract_rejected"
    assert len(client.prompts) == 1
    assert client.closed == ["fixture", "fixture"]
    assert saved.read_bytes() == previous


def test_new_binding_after_planning_requires_an_explicit_fresh_iteration(turn):
    client, run = turn
    run()
    client.open_id = client.result_id = "next"
    with pytest.raises(BuiltInHostError) as failure:
        run({"action": "start_new", "context_policy": {"mode": "resume"}})
    assert failure.value.failure_kind == "contract_rejected"
    assert len(client.sessions) == 1
    run({"action": "start_new", "context_policy": {"mode": "fresh"}})
    assert len(client.prompts) == 2
    assert "resume" not in client.sessions[-1]


def test_recovery_refuses_a_saved_session_that_no_longer_matches_the_request(turn):
    client, run = turn
    run()
    with pytest.raises(BuiltInHostError, match="binding_changed"):
        run({"action": "resume", "native_session_sha256": native_session_digest("outdated")})
    assert len(client.sessions) == 1


def test_changed_native_identity_at_completion_preserves_the_prior_binding(turn, tmp_path):
    client, run = turn
    client.result_id = "unexpected"
    with pytest.raises(BuiltInHostError) as failure:
        run()
    assert failure.value.failure_kind == "contract_rejected"
    saved = next(tmp_path.glob("goals/*/turn-sessions/*.oar-scripted.json"))
    assert json.loads(saved.read_text())["session_id"] == "original"


@pytest.mark.parametrize(("outcome", "kind"), [
    ({"kind": "ended", "outcome": {"kind": "aborted"}}, "contract_rejected"),
    ({"kind": "ended", "outcome": {"kind": "failed"}}, "unknown"),
    (OarHostError("invalid_response", "unexpected stream response"), "unknown"),
])
def test_native_failures_keep_the_typed_host_error(turn, outcome, kind):
    client, run = turn
    client.outcome = outcome
    with pytest.raises(BuiltInHostError) as failure:
        run()
    assert failure.value.failure_kind == kind


def test_omitted_deadline_reaches_the_native_and_stream_transports(turn):
    client, run = turn
    run()
    params, transport = client.prompts[0]
    assert "timeoutMs" not in params
    assert transport["timeout"] is None


def test_fractional_deadline_interrupts_native_turn_and_pins_the_recovery(tmp_path):
    client = OarSessionClient(runtime_dir=tmp_path / "daemon", sessions_db_path=tmp_path / "sessions.db",
                              allow_scripted_runtime=True)
    try:
        client.health()  # This case requires a live native turn with a recoverable identity.
        with pytest.raises(BuiltInHostError) as failure:
            run_oar_turn_host(
                _signed_request(todo_id="todo_timeout"), runtime_id="scripted", runtime_root=tmp_path,
                project=tmp_path, oar_client=client, timeout_seconds=0.5,
                oar_scripted_turns=[{"delayMs": 1_500, "text": '{"result_kind":"wait","summary":"Late"}'}],
            )
        assert failure.value.failure_kind == "executor_timeout"
        saved = next(tmp_path.glob("goals/*/turn-sessions/*.oar-scripted.json"))
        assert failure.value.native_session_sha256 == native_session_digest(json.loads(saved.read_text())["session_id"])
        row, = client.list_persisted_sessions()["sessions"]
        records = client.read_persisted_session(row["session_key"])["records"]
        assert any(record["kind"] == "request" and record["body"]["kind"] == "prompt" for record in records)
        assert client.list_sessions()["active_sessions"] == 0
    finally:
        client.shutdown()
        client.close_transport()


@pytest.fixture(params=["file", "sqlite"])
def oar_cli(tmp_path, monkeypatch, capsys, request):
    from loopx.cli import main as cli_main
    from loopx.control_plane.turn_driver import oar_turn_host
    from tests.test_loopx_turn_driver import _write_live_fixture

    project, runtime, registry = _write_live_fixture(tmp_path, provider=request.param)
    monkeypatch.chdir(project)
    client = NativeClient()
    monkeypatch.setattr(oar_turn_host, "default_oar_client", lambda: client)

    def cli(command, *flags):
        code = cli_main([
            "--registry", str(registry), "--runtime-root", str(runtime), "--format", "json",
            "turn", command, "--goal-id", "loopx-turn-fixture", "--agent-id", "codex-fixture", *flags,
        ])
        return code, json.loads(capsys.readouterr().out)

    def run(runtime_id, *flags):
        return cli("run-once", "--host", "oar", "--oar-runtime", runtime_id,
                   "--project", str(project), "--no-global-sync", "--execute", *flags)

    return runtime, client, cli, run


def test_reserved_turn_requires_original_runtime_only_for_dispatch(oar_cli, monkeypatch):
    from loopx.control_plane.turn_driver import executor

    runtime, client, _, run = oar_cli

    class Interrupted(BaseException):
        pass

    def interrupt(*args, **kwargs):
        raise Interrupted

    with monkeypatch.context() as patch:
        patch.setattr(executor, "_host_result_stage", interrupt)
        with pytest.raises(Interrupted):
            run("pi", "--turn-instance-id", "before-dispatch")

    journal, = (runtime / "goals/loopx-turn-fixture/turns").glob("*.json")
    before = journal.read_bytes()
    saved = json.loads(before)
    assert saved["host_attempt_count"] == 0 and saved["plan"]["oar_runtime"] == "pi"
    resume = ("--resume-turn-key", saved["turn_key"])
    assert run("opencode", *resume)[0] != 0
    assert not client.sessions and journal.read_bytes() == before
    code, result = run("pi", *resume)
    assert code == 0 and result["status"] == "stopped"
    terminal = journal.read_bytes()
    code, replay = run("opencode", *resume)
    assert code == 0 and replay["status"] == "stopped"
    assert len(client.sessions) == len(client.prompts) == 1
    assert journal.read_bytes() == terminal


@pytest.mark.parametrize("failure_kind", ["executor_timeout", "transport_lost"])
def test_journal_retry_uses_original_oar_runtime(oar_cli, failure_kind):
    from loopx.control_plane.runtime.document_io import atomic_write_private_json

    runtime, client, cli, run = oar_cli
    # Two distinct runtime namespaces can issue the same native id.
    for name in ("opencode", "pi"):
        assert run(name, "--turn-instance-id", name)[0] == 0
    client.outcome = OarHostError(failure_kind, "fixture", failure_kind=failure_kind)
    code, failure = run("pi", "--turn-instance-id", "timeout")
    assert code and client.sessions[-1]["resume"] == "original"
    key = failure["resume_turn_key"]
    journal = runtime / "goals/loopx-turn-fixture/turns" / (key.split(":")[-1] + ".json")
    binding, = runtime.rglob("*.oar-pi.json")
    original = json.loads(binding.read_bytes())
    before = journal.read_bytes()

    def can_retry():
        _, result = cli("inspect-journal", "--turn-key", key, "--retry-failed-turn")
        return result["recovery_decision"]["can_continue"]

    assert can_retry()
    atomic_write_private_json(binding, {**original, "session_id": "replacement"})
    assert not can_retry()
    retry = ("--resume-turn-key", key, "--retry-failed-turn")
    client.open_id = client.result_id = "replacement"
    client.outcome = {"kind": "ended", "outcome": {"kind": "completed"}}
    assert run("pi", *retry)[0] != 0
    assert len(client.sessions) == len(client.prompts) == 3
    client.open_id = client.result_id = "original"
    atomic_write_private_json(binding, original)
    assert can_retry()
    assert run("opencode", *retry)[0] != 0
    assert len(client.sessions) == 3 and journal.read_bytes() == before
    code, result = run("pi", *retry)
    assert code == 0 and result["status"] == "stopped"
    assert len(client.sessions) == 4 and client.sessions[-1]["resume"] == "original"


@pytest.mark.parametrize("resumed", [False, True])
@pytest.mark.parametrize("phase", ["open", "outcome", "rejected", "interrupted", "incomplete"])
def test_oar_failure_keeps_only_the_selected_resume_identity(turn, monkeypatch, resumed, phase):
    client, run = turn
    if resumed:
        run()
    if phase == "open":
        def unavailable(*args, **kwargs):
            raise OarHostError("transport_lost", "fixture", failure_kind="transport_lost")

        monkeypatch.setattr(client, "open_session", unavailable)
    elif phase == "outcome":
        client.outcome = {"kind": "ended", "outcome": {"kind": "failed"},
                          "loopx_failure": {"failure_kind": "rate_limited"}}
    else:
        client.outcome = {"kind": phase}
    with pytest.raises(BuiltInHostError) as failure:
        run({"action": "resume" if resumed else "start_new"})
    expected = {"open": "transport_lost", "outcome": "rate_limited"}.get(phase, "contract_rejected")
    assert failure.value.failure_kind == expected
    assert failure.value.native_session_sha256 == (native_session_digest("original") if resumed else None)


def test_chat_prompt_identity_survives_lost_reply_and_cold_readback(tmp_path, monkeypatch):
    from contextlib import nullcontext
    from uuid import UUID

    from loopx.chat.agent import CodexChatAgentError
    from loopx.chat.oar_chat_adapter import OarChatAdapter

    options = {"sessions_db_path": tmp_path / "archive" / "sessions.sqlite", "allow_scripted_runtime": True}
    client = OarSessionClient(runtime_dir=tmp_path / "sender", **options)
    adapter = OarChatAdapter(
        runtime_id="scripted", display_name="Fixture", work_dir=tmp_path, session_id="fixture",
        oar_client=client, permission_mode="unrestricted_explicit",
        oar_scripted_turns=[{"text": "first"}, {"text": "second"}],
    )
    adapter._launch_guard = nullcontext
    policy = {"type": "unrestricted_explicit", "permissionMode": "unrestricted_explicit",
              "sandboxEnforced": False, "readOnlyEnforced": False}
    started = []

    def observe(kind, payload):
        if kind == "turn.started":
            started.append(payload["upstream_turn_id"])

    def lose_reply(*args, **kwargs):
        reply = send(*args, **kwargs)
        assert reply["turn_id"] == started[-1] and reply["outcome"]["kind"] == "completed"
        raise OarHostError("oar_stream_closed", "Lost reply", failure_kind="transport_lost")

    try:
        adapter.start_native_task_turn("Check", observe, policy)
        send = client.prompt_stream
        with monkeypatch.context() as loss:
            loss.setattr(client, "prompt_stream", lose_reply)
            with pytest.raises(CodexChatAgentError) as lost:
                adapter.start_native_task_turn("Check", observe, policy)
        assert lost.value.error_code == "transport_lost"
        assert len(set(started)) == 2
        key = adapter._oar_session_key
        assert key
    finally:
        adapter.close_session()
        client.shutdown()
        client.close_transport()

    cold = OarSessionClient(runtime_dir=tmp_path / "reader", **options)
    try:
        archive = cold.read_records(key)
        assert archive["status"] == "closed"
        requests = [row["body"]["inputId"] for row in archive["records"]
                    if row["kind"] == "request" and row["body"]["kind"] == "prompt"]
        assert requests == [str(UUID(turn)) for turn in started]
        assert cold.health()["active_sessions"] == 0
    finally:
        cold.shutdown()
        cold.close_transport()
