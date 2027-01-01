"""End-to-end tests for Python OarSessionClient <-> Node 24 OarSessionHost daemon,
including live NDJSON streaming, runtime catalog, session telemetry, DSH/Codex
OAR Turn adapters, ACP runtime promotion, and in-process serveMcpTools callbacks.
"""
from __future__ import annotations

import json
import os
import signal
import socket
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import pytest

from loopx.chat.acp import resolve_oar_acp_runtime
from loopx.control_plane.turn_driver.codex_cli import (
    build_oar_codex_session_params,
    run_codex_cli_host,
)
from loopx.control_plane.turn_driver.host_failure import BuiltInHostError
from loopx.hosts import oar_client
from loopx.hosts.oar_client import (
    OAR_EXECUTION_ENGINE_ENV,
    OarHostEndpoint,
    OarHostError,
    OarSessionClient,
    collect_oar_runtime_readiness,
    oar_execution_engine_selected,
)


def test_prompt_stream_distinguishes_explicit_and_default_deadlines(tmp_path: Path) -> None:
    client = OarSessionClient(
        runtime_dir=tmp_path / "deadlines", timeout_seconds=0.2, allow_scripted_runtime=True,
    )
    try:
        for unbounded in (False, True):
            session = client.open_session({
                "runtimeId": "scripted", "cwd": str(tmp_path),
                "scriptedTurns": [{"delayMs": 600, "text": "Completed after the default timeout."}],
            }, timeout=5)
            payload = {"sessionKey": session["session_key"], "input": "Continue."}
            if unbounded:
                assert client.prompt_stream(payload)["outcome"]["kind"] == "completed"
            else:
                with pytest.raises(OarHostError) as exc:
                    client.prompt_stream(payload, timeout=0.2)
                assert exc.value.code == "oar_prompt_timeout"
            client.close_session(str(session["session_key"]))
    finally:
        client.shutdown()
        client.close_transport()


def test_cold_bounded_codex_expires_while_waiting_for_daemon_startup_lock(tmp_path: Path, monkeypatch):
    from types import SimpleNamespace

    from loopx.control_plane.turn_driver.host_failure import BuiltInHostError
    from loopx.file_lock import exclusive_cross_runtime_file_lock, exclusive_file_lock
    from loopx.hosts import oar_client, oar_deadline
    from tests.test_loopx_turn_codex_cli import _request

    runtime_dir = tmp_path / "daemon"
    runtime_dir.mkdir(mode=0o700)
    client = OarSessionClient(runtime_dir=runtime_dir, allow_scripted_runtime=True)
    fingerprint = oar_client._source_fingerprint()
    monkeypatch.setattr("loopx.hosts.oar_client._source_fingerprint", lambda: fingerprint)
    locator = f"oar-host-{fingerprint[:16]}-scripted.json.startup"
    startup_limits = []

    def startup_lock(path, **kwargs):
        startup_limits.append(kwargs["timeout_seconds"])
        return exclusive_cross_runtime_file_lock(path, **kwargs)

    monkeypatch.setattr("loopx.hosts.oar_client.exclusive_cross_runtime_file_lock", startup_lock)
    request = _request()
    with exclusive_file_lock(runtime_dir / locator):
        with pytest.raises(BuiltInHostError) as timed_out:
            run_codex_cli_host(request, project=tmp_path, runtime_root=tmp_path / "runtime",
                               oar_client=client, oar_runtime_id="scripted", timeout_seconds=0.1)
        assert timed_out.value.failure_kind == "executor_timeout"

        # Public host preparation may spend the entire budget before opening.
        # Inspect the real startup lock independently, with 40 ms spent on setup.
        startup_limits.clear()
        clock = SimpleNamespace(monotonic=lambda: 0.0)
        monkeypatch.setattr(oar_deadline, "time", clock)
        monkeypatch.setattr(oar_client, "time", clock)
        deadline = oar_deadline.OarTurnDeadline(0.1)
        clock.monotonic = lambda: 0.04
        with pytest.raises(OarHostError) as startup_timeout:
            deadline.open(client, {"runtimeId": "scripted", "cwd": str(tmp_path)})
        assert startup_timeout.value.failure_kind == "executor_timeout"
        assert startup_limits == pytest.approx([0.06])
    assert list(runtime_dir.glob("oar-host-*-scripted.json")) == []
    assert not list((tmp_path / "runtime").rglob("turn-sessions/*.json"))


def test_expired_prompt_sends_fenced_abort_with_shared_control_channel_busy(tmp_path: Path) -> None:
    client = OarSessionClient(runtime_dir=tmp_path / "daemon", allow_scripted_runtime=True)
    try:
        opened = client.open_session({
            "runtimeId": "scripted", "cwd": str(tmp_path),
            "scriptedTurns": [{"delayMs": 4_000, "text": "Late"}, {"text": "Ready"}],
        })
        key = str(opened["session_key"])
        # Another session holds a shared control RPC. Timeout cleanup must
        # still reach the native turn without waiting for that RPC.
        client._control_lock.acquire()
        release = threading.Timer(3, client._control_lock.release)
        release.start()
        try:
            started = time.monotonic()
            with pytest.raises(OarHostError, match="timed out"):
                # Snake-case wins for both identities in the host's prompt decoder.
                client.prompt_stream({"session_key": key, "sessionKey": "other-session", "input": "Slow",
                                      "turn_id": "slow", "turnId": "other-turn"}, timeout=0.1)
            assert time.monotonic() - started < 2
            assert client.prompt_stream({"sessionKey": key, "input": "Continue"}, timeout=2)["text"] == "Ready"
            assert client.close_session(key, timeout=0.25)["closed"] is True
        finally:
            release.cancel()
            release.join()
            if client._control_lock.locked():
                client._control_lock.release()
    finally:
        client.shutdown()
        client.close_transport()


@pytest.mark.parametrize("receipt_timeout", [False, True])
def test_expired_reader_without_a_turn_id_leaves_the_next_clients_turn_running(tmp_path: Path, receipt_timeout) -> None:
    first = OarSessionClient(runtime_dir=tmp_path, allow_scripted_runtime=True)
    second = OarSessionClient(runtime_dir=tmp_path, allow_scripted_runtime=True)
    held, release = threading.Event(), threading.Event()

    def delay_first_completion(event: dict[str, object]) -> None:
        if event.get("kind") == "turn_ended":
            held.set()
            assert release.wait(5)
            if receipt_timeout:
                raise TimeoutError("event receipt timed out")

    try:
        session = first.open_session({
            "runtimeId": "scripted", "cwd": str(tmp_path),
            "scriptedTurns": [{"text": "first"}, {"delayMs": 1500, "text": "second"}],
        })
        key = str(session["session_key"])
        second.health()
        with ThreadPoolExecutor(2) as pool:
            stale = pool.submit(first.prompt_stream, {"sessionKey": key, "input": "first"},
                                timeout=0.35, on_event=delay_first_completion)
            try:
                assert held.wait(3)
                release_after = time.monotonic() + 0.4
                deadline = time.monotonic() + 3
                while second.session_telemetry(key, status_only=True)["status"]["kind"] != "idle":
                    assert time.monotonic() < deadline
                    time.sleep(0.01)
                active = pool.submit(second.prompt_stream, {"sessionKey": key, "input": "second"}, timeout=4)
                while second.session_telemetry(key, status_only=True)["status"]["kind"] != "running":
                    assert time.monotonic() < deadline
                    time.sleep(0.01)
                time.sleep(max(0, release_after - time.monotonic()))
            finally:
                release.set()
            with pytest.raises(OarHostError) as error:
                stale.result(timeout=2)
            assert error.value.code == "oar_prompt_timeout"
            outcome = active.result(timeout=4)
            assert outcome["outcome"]["kind"] == "completed" and outcome["text"] == "second"
    finally:
        release.set()
        second.shutdown()
        first.close_transport()
        second.close_transport()


@pytest.mark.parametrize(("failure", "expected_kind", "expected_reason"), [
    (TimeoutError, "executor_timeout", "codex_cli_timeout"),
    (ConnectionResetError, "transport_lost", "codex_cli_transport_lost"),
])
def test_bounded_codex_releases_native_session_when_open_acknowledgement_is_lost(
    tmp_path: Path, monkeypatch, failure, expected_kind, expected_reason,
):
    from tests.test_loopx_turn_codex_cli import _request

    client = OarSessionClient(runtime_dir=tmp_path / "daemon", allow_scripted_runtime=True)
    try:
        client.health()
        read_line = client._read_line_from

        def lose_first_reply(sock, buf, *args):
            read_line(sock, buf, *args)
            monkeypatch.setattr(client, "_read_line_from", read_line)
            raise failure("dropped open acknowledgement")

        monkeypatch.setattr(client, "_read_line_from", lose_first_reply)
        with pytest.raises(BuiltInHostError) as caught:
            run_codex_cli_host(_request(), project=tmp_path, runtime_root=tmp_path / "runtime",
                               oar_client=client, oar_runtime_id="scripted", timeout_seconds=2)
        assert caught.value.failure_kind == expected_kind
        assert caught.value.reason == expected_reason
        assert client.list_sessions()["active_sessions"] == 0
    finally:
        client.shutdown()
        client.close_transport()


@pytest.mark.parametrize("discard_reply", [False, True])
def test_managed_open_socket_owns_only_its_workbench_session(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, discard_reply: bool,
) -> None:
    runtime_dir = tmp_path / "oar"
    owner = OarSessionClient(runtime_dir=runtime_dir, idle_ms=300, allow_scripted_runtime=True)
    observer = OarSessionClient(runtime_dir=runtime_dir, allow_scripted_runtime=True)
    options = {"runtimeId": "scripted", "cwd": str(tmp_path)}
    try:
        ordinary = owner.open_session(options)
        managed_options = {**options, "permissionMode": "unrestricted_explicit", "env": {}, "workbenchEnvironment": True}
        if discard_reply:
            read_line = owner._read_line_from

            def lose_acknowledgement(sock: socket.socket, buf: bytearray, timeout: float, deadline: float | None) -> bytes:
                read_line(sock, buf, timeout, deadline)  # The native session exists, but the bridge never gets its key.
                raise TimeoutError("dropped open acknowledgement")

            monkeypatch.setattr(owner, "_read_line_from", lose_acknowledgement)
            with pytest.raises(TimeoutError, match="dropped open acknowledgement"):
                owner.open_session(managed_options)
        else:
            managed = owner.open_session(managed_options)
            # Prompts and status use separate sockets. Silence on the open socket
            # must therefore never release a healthy Workbench session.
            time.sleep(0.45)
            status = owner.session_telemetry(str(managed["session_key"]), status_only=True)
            assert set(status) == {"session_key", "status", "context_usage", "model", "effort"}
            assert status["session_key"] == managed["session_key"]
            owner.close_transport()
        deadline = time.monotonic() + 3
        while observer.list_sessions()["active_sessions"] != 1:
            assert time.monotonic() < deadline, "Workbench session survived loss of its owner"
            time.sleep(0.02)
        assert "resources" in observer.session_telemetry(str(ordinary["session_key"]))
    finally:
        owner.close_transport()
        observer.shutdown()
        observer.close_transport()


@pytest.mark.parametrize("delivered", [False, True])
def test_retiring_session_reconciles_a_lost_close(tmp_path: Path, monkeypatch, delivered: bool) -> None:
    client = OarSessionClient(runtime_dir=tmp_path / "host", allow_scripted_runtime=True)
    exchange = client._exchange
    calls = []

    def interrupted(method, params, **kwargs):
        if method in ("oar.close_session", "oar.session_telemetry"):
            assert kwargs["existing_host_only"] and params["session_key"] == key
            calls.append(method)
            if len(calls) == 1:
                if delivered:
                    exchange(method, params, **kwargs)
                raise ConnectionResetError("lost transport")
        return exchange(method, params, **kwargs)

    try:
        options = {"runtimeId": "scripted", "cwd": str(tmp_path)}
        key = str(client.open_session(options)["session_key"])
        receiver = client.open_session(options)["session_key"]
        with monkeypatch.context() as patch:
            patch.setattr(client, "_exchange", interrupted)
            if delivered:
                with pytest.raises(ConnectionResetError):
                    client.close_session(key, existing_host_only=True)
            else:
                assert client.close_session(key, existing_host_only=True)["closed"] is True
        assert calls == ["oar.close_session", "oar.session_telemetry"] + ([] if delivered else ["oar.close_session"])
        assert [row["session_key"] for row in client.list_sessions()["sessions"]] == [receiver]
    finally:
        client.shutdown()
        client.close_transport()


@pytest.mark.parametrize("key, state", [("other", "idle"), ("original", "running")])
def test_retiring_session_requires_the_same_idle_handle(monkeypatch, key, state) -> None:
    client = OarSessionClient()
    calls = []

    def exchange(method, params, **kwargs):
        calls.append(method)
        if method == "oar.close_session":
            raise ConnectionResetError("lost transport")
        return {"session_key": key, "status": {"kind": state}}

    monkeypatch.setattr(client, "_exchange", exchange)
    with pytest.raises(ConnectionResetError):
        client.close_session("original", existing_host_only=True)
    assert calls == ["oar.close_session", "oar.session_telemetry"]


def test_status_only_never_restarts_a_lost_host(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    runtime_dir = tmp_path / "oar"
    client = OarSessionClient(runtime_dir=runtime_dir, allow_scripted_runtime=True)
    other = OarSessionClient(runtime_dir=runtime_dir, allow_scripted_runtime=True)
    try:
        with pytest.raises(OarHostError, match="No OAR host"):
            client.session_telemetry("unknown", status_only=True)
        opened = client.open_session({"runtimeId": "scripted", "cwd": str(tmp_path)})
        other.shutdown()
        # The read may reconnect to the same endpoint but must never replace it.
        monkeypatch.setattr(client, "_ensure_daemon", lambda: pytest.fail("status attempted to restart the host"))
        with pytest.raises((OarHostError, OSError)):
            client.session_telemetry(str(opened["session_key"]), status_only=True)
    finally:
        client.close_transport()
        other.close_transport()


def test_second_client_continues_session_after_launcher_process_exits(tmp_path: Path) -> None:
    launcher = """
import json, sys
from pathlib import Path
from loopx.hosts.oar_client import OarSessionClient
root = Path(sys.argv[1])
client = OarSessionClient(runtime_dir=root / "host", allow_scripted_runtime=True)
session = client.open_session({"runtimeId": "scripted", "cwd": str(root),
                              "scriptedTurns": [{"text": "Second client's reply."}]})
ready = root / "ready.json"
pending = ready.with_suffix(".tmp")
pending.write_text(json.dumps({"pid": client.health()["pid"], "key": session["session_key"]}))
pending.replace(ready)
sys.stdin.readline()
"""
    ready = tmp_path / "ready.json"
    client = OarSessionClient(runtime_dir=tmp_path / "host", allow_scripted_runtime=True)
    with subprocess.Popen([sys.executable, "-c", launcher, str(tmp_path)], stdin=subprocess.PIPE) as first:
        try:
            deadline = time.monotonic() + 30
            while not ready.exists():
                assert first.poll() is None and time.monotonic() < deadline, "Launcher did not open a session"
                time.sleep(0.025)
            session = json.loads(ready.read_text())
            assert client.health()["pid"] == session["pid"]
            # The real daemon must publish a natively private locator before
            # either client can discover it, including a protected Windows DACL.
            locators = list((tmp_path / "host").glob("oar-host-*.json"))
            assert len(locators) == 1
            oar_client.require_private_path(locators[0])
            first.communicate(input=b"exit\n", timeout=10)
            assert first.returncode == 0
            reply = client.prompt({"session_key": session["key"], "input": "Continue after launcher exit."})
            assert reply["text"] == "Second client's reply."
            assert client.health()["pid"] == session["pid"]
        finally:
            if first.poll() is None:
                first.kill()
            if ready.exists():
                client.shutdown()
            client.close_transport()


def test_oar_execution_engine_selection_flag() -> None:
    assert oar_execution_engine_selected({}) is True
    assert oar_execution_engine_selected({OAR_EXECUTION_ENGINE_ENV: "oar"}) is True
    assert oar_execution_engine_selected({OAR_EXECUTION_ENGINE_ENV: " OAR "}) is True
    with pytest.raises(OarHostError, match="has been removed") as legacy_exc:
        oar_execution_engine_selected({OAR_EXECUTION_ENGINE_ENV: "legacy"})
    assert legacy_exc.value.code == "oar_legacy_engine_removed"
    assert legacy_exc.value.failure_kind == "contract_rejected"
    with pytest.raises(OarHostError, match="Unsupported") as invalid_exc:
        oar_execution_engine_selected({OAR_EXECUTION_ENGINE_ENV: "invalid"})
    assert invalid_exc.value.code == "oar_legacy_engine_removed"


def test_collect_oar_runtime_readiness_reports_node_and_package() -> None:
    snap = collect_oar_runtime_readiness()
    assert snap["schema_version"] == "loopx_oar_readiness_v0"
    assert snap["minimum_node_version"] == "24.21.0"
    assert snap["oar_package_installed"] is True
    assert snap["oar_version"] == "0.145.0"
    assert snap["ready"] is True


def test_source_oar_pin_checked_before_daemon_launch_or_reuse(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from loopx.doctor import _oar_runtime_doctor_check, _oar_runtime_from_effect_readiness

    monkeypatch.setattr(oar_client, "_repo_root", lambda: tmp_path)
    (tmp_path / "package.json").write_text('{"dependencies":{"@botiverse/oar":"2.0.0"}}')
    installed = oar_client.oar_package_manifest_path()
    installed.parent.mkdir(parents=True)
    installed.write_text('{"version":"1.0.0"}')
    snapshot = collect_oar_runtime_readiness()
    assert snapshot["oar_package_installed"] and not snapshot["ready"]
    effect = _oar_runtime_from_effect_readiness({"status": "ready"})
    assert not effect["ready"]
    assert "npm ci" in _oar_runtime_doctor_check(effect, {})["detail"]
    client = OarSessionClient(runtime_dir=tmp_path / "isolated")
    with pytest.raises(OarHostError, match="npm ci"):
        client.open_session({"runtimeId": "codex", "cwd": str(tmp_path)})
    assert not (tmp_path / "isolated").exists()
    installed.write_text('{"version":"2.0.0"}')
    assert collect_oar_runtime_readiness()["ready"]
    wheel = oar_client._server_entrypoint().parent / installed.relative_to(tmp_path)
    wheel.parent.mkdir(parents=True)
    wheel.write_text('{"version":"3.0.0"}')
    installed.write_text('{"version":"1.0.0"}')
    bundled = collect_oar_runtime_readiness()
    assert bundled["ready"] and bundled["oar_version"] == "3.0.0"


def test_acp_command_promotion_detects_oar_native_runtimes() -> None:
    assert resolve_oar_acp_runtime(("kimi", "acp")) == "kimi"
    assert resolve_oar_acp_runtime(("/usr/local/bin/opencode", "acp")) == "opencode"
    assert resolve_oar_acp_runtime(("agy", "acp")) == "antigravity"
    assert resolve_oar_acp_runtime(("qwen", "--acp")) == "qwen"
    assert resolve_oar_acp_runtime(("kiro-cli", "acp")) is None
    assert resolve_oar_acp_runtime(("python3", "custom-acp.py")) is None


def test_build_oar_codex_session_params_enforces_sandbox_and_write_dir(tmp_path: Path) -> None:
    params = build_oar_codex_session_params(
        project=tmp_path,
        sandbox="read-only",
        model="gpt-5.4",
        reasoning_effort="high",
        session_id="thread-abc",
        result_schema={"type": "object"},
        mcp_server={"name": "loopx_delegation", "command": ["python3", "-m", "mcp"]},
        mcp_turn_environment={"LOOPX_TURN_KEY": "sha256:abc"},
        write_directory=tmp_path / "src",
        executable_path="/usr/bin/codex",
    )
    assert params["runtimeId"] == "codex"
    assert params["permissionMode"] == "workspace_write"
    assert params["writeDirectory"] == str(tmp_path / "src")
    assert params["resume"] == "thread-abc"
    if os.name == "posix":
        assert 'shell_environment_policy.set.LOOPX_EFFECT_RUNTIME_TRANSPORT="stdio"' in params["launchArgs"]
    assert params["outputSchema"] == {"type": "object"}
    assert params["mcpServers"][0]["name"] == "loopx_delegation"
    assert params["mcpServers"][0]["env"] == {"LOOPX_TURN_KEY": "sha256:abc"}


def test_oar_session_client_roundtrip_streaming_telemetry_and_shutdown(tmp_path: Path) -> None:
    client = OarSessionClient(
        runtime_dir=tmp_path / "oar-host",
        idle_ms=30_000,
        allow_scripted_runtime=True,
    )
    try:
        health1 = client.health()
        assert health1["ok"] is True
        assert health1["active_sessions"] == 0
        pid = health1["pid"]

        # Second call reuses the same persistent Keep-Alive socket & daemon PID.
        health2 = client.health()
        assert health2["pid"] == pid

        # Catalog lists all built-in OAR runtimes.
        catalog = client.list_runtimes()
        assert catalog["schema_version"] == "loopx_oar_runtime_catalog_v0"
        runtime_ids = [item["runtime_id"] for item in catalog["runtimes"]]  # type: ignore[index]
        assert {"codex", "claude", "dsh", "kimi", "opencode", "antigravity"} <= set(runtime_ids)

        # Probing a built-in OAR runtime loads only that runtime lazily.
        probed = client.probe_runtime("dsh")
        assert probed["schema_version"] == "loopx_oar_runtime_probe_v0"
        assert probed["runtime_id"] == "dsh"
        assert probed["min_version"] == "0.2.1-rc.5"
        assert client.health()["loaded_runtimes"] == ["dsh"]

        # Live streaming over dedicated connection + session list + telemetry.
        opened = client.open_session(
            {
                "runtimeId": "scripted",
                "cwd": str(tmp_path),
                "permissionMode": "read_only",
                "scriptedTurns": [{"thought": "thinking", "chunks": ["hello ", "stream"]}],
            }
        )
        session_key = str(opened["session_key"])
        assert client.list_sessions()["active_sessions"] == 1

        streamed_events: list[dict[str, object]] = []
        result = client.prompt_stream(
            {"sessionKey": session_key, "input": "ping", "inputId": "client-stream-1"},
            on_event=streamed_events.append,
        )
        assert result["kind"] == "ended"
        assert result["text"] == "hello stream"
        assert result["loopx_failure"] is None
        assert any(ev.get("kind") == "text_delta" for ev in streamed_events)

        telemetry = client.session_telemetry(session_key)
        assert telemetry["schema_version"] == "loopx_oar_session_telemetry_v0"
        assert telemetry["session_key"] == session_key

        assert client.close_session(session_key)["closed"] is True
        assert client.list_sessions()["active_sessions"] == 0

        # Unknown runtime fails with typed OarHostError.
        with pytest.raises(OarHostError) as exc:
            client.probe_runtime("nonexistent-runtime-xyz")
        assert exc.value.code == "oar_unknown_runtime"

        # open_session decodes snake_case runtime_id instead of passing undefined.
        with pytest.raises(OarHostError) as open_exc:
            client.open_session({"runtime_id": "nonexistent-runtime-xyz", "cwd": str(tmp_path)})
        assert open_exc.value.code == "oar_unknown_runtime"

        # answer_question is routed through the daemon RPC (session_not_found, not unknown_method).
        with pytest.raises(OarHostError) as answer_exc:
            client.answer_question("missing-session", "q-1", {"kind": "declined", "reason": "test"})
        assert answer_exc.value.code == "oar_session_not_found"

        # Graceful shutdown retires the daemon cleanly.
        stopped = client.shutdown()
        assert stopped["status"] == "shutting_down"
        assert stopped["disposed_sessions"] == 0
    finally:
        client.close_transport()


def test_run_codex_cli_host_executes_and_maps_failures_via_oar(tmp_path: Path) -> None:
    from test_loopx_turn_codex_cli import _request

    client = OarSessionClient(
        runtime_dir=tmp_path / "oar-codex-host",
        idle_ms=30_000,
        allow_scripted_runtime=True,
    )
    req = _request()
    expected_result: dict[str, Any] = {
        "schema_version": "loopx_turn_result_v0",
        "turn_key": req["turn_key"],
        "result_kind": "validated_progress",
        "completed_phases": ["host_execute", "typed_result"],
        "classification": "oar_codex_progress",
        "summary": "Completed bounded Codex Turn on OarSessionHost.",
        "recommended_action": "Continue next todo.",
        "work_evidence": {"summary": "patched module"},
        "validation_evidence": {"summary": "unit tests green"},
    }
    try:
        result = run_codex_cli_host(
            req,
            runtime_root=tmp_path / "runtime",
            project=tmp_path,
            sandbox="read-only",
            oar_client=client,
            oar_runtime_id="scripted",
            oar_scripted_turns=[{"text": json.dumps(expected_result)}],
        )
        assert result["result_kind"] == "validated_progress"
        assert result["summary"] == "Completed bounded Codex Turn on OarSessionHost."

        # Failure path surfaces typed BuiltInHostError cleanly.
        req_fail = _request()
        req_fail["session"]["context_policy"] = {"mode": "fresh"}
        with pytest.raises(BuiltInHostError) as failed:
            run_codex_cli_host(
                req_fail,
                runtime_root=tmp_path / "runtime",
                project=tmp_path,
                sandbox="read-only",
                oar_client=client,
                oar_runtime_id="scripted",
                oar_scripted_turns=[{"failure": "simulated upstream error"}],
            )
        assert failed.value.reason.startswith("codex_cli_")
    finally:
        client.shutdown()
        client.close_transport()


@pytest.mark.parametrize("outcome", ["accept", "timeout", "fallback"])
def test_codex_oar_only_adopts_a_fresh_epoch_session_after_settlement(tmp_path: Path, outcome: str) -> None:
    from loopx.control_plane.turn_driver.codex_sessions import adopt_native_session_candidate
    from loopx.control_plane.turn_driver.host_binding import HostResultWithSessionCandidate
    from test_loopx_turn_codex_cli import _request, _session_files

    client = OarSessionClient(runtime_dir=tmp_path / "host", allow_scripted_runtime=True)
    root = tmp_path / "runtime"
    req = _request()
    text = json.dumps({"result_kind": "validated_progress", "classification": "progress", "summary": "Checked state."})
    options = dict(runtime_root=root, project=tmp_path, oar_client=client, oar_runtime_id="scripted")
    try:
        run_codex_cli_host(req, **options, oar_scripted_turns=[{"text": text}])
        binding, = _session_files(root)
        previous = binding.read_bytes()
        req["session"]["context_policy"] = {"mode": "fresh"}
        req["epoch_prefetch"] = {"operator": "EpochReset" if outcome == "fallback" else "KeepRaw"}

        def finalize(source):
            return {**source, "epoch_prefetch": {"operator": "KeepRaw" if outcome == "fallback" else "EpochReset"}}

        if outcome == "timeout":
            with pytest.raises(BuiltInHostError) as error:
                run_codex_cli_host(req, **options, finalize_request=finalize, timeout_seconds=1,
                                   oar_scripted_turns=[{"delayMs": 2000, "text": text}])
            assert error.value.failure_kind == "executor_timeout"
            assert error.value.native_session_sha256 is None
            assert binding.read_bytes() == previous
            return

        result = run_codex_cli_host(req, **options, finalize_request=finalize, oar_scripted_turns=[{"text": text}])
        if outcome == "fallback":
            assert not isinstance(result, HostResultWithSessionCandidate)
            assert json.loads(binding.read_bytes())["session_id"] != json.loads(previous)["session_id"]
            return
        assert isinstance(result, HostResultWithSessionCandidate)
        assert binding.read_bytes() == previous
        assert result.candidate["previous_binding"] == json.loads(previous)
        assert result.candidate["session_id"] != json.loads(previous)["session_id"]
        assert adopt_native_session_candidate(root, result.candidate, None)
        assert json.loads(binding.read_bytes())["session_id"] == result.candidate["session_id"]
    finally:
        client.shutdown()
        client.close_transport()


@pytest.mark.parametrize("control_method", ["abort", "close_session", "shutdown"])
def test_oar_client_live_control_operations_do_not_block_behind_inflight_prompt(
    tmp_path: Path, control_method: str,
) -> None:
    """A live control request must reach the daemon before the prompt returns."""
    received_order: list[str] = []
    control_seen = threading.Event()
    prompt_started = threading.Event()
    server_sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    server_sock.bind(("127.0.0.1", 0))
    server_sock.listen(8)
    port = server_sock.getsockname()[1]
    token = "test-token-123"
    stop_event = threading.Event()

    def handle_conn(conn: socket.socket) -> None:
        with conn:
            buf = bytearray()
            while not stop_event.is_set():
                data = conn.recv(65536)
                if not data:
                    return
                buf.extend(data)
                while b"\n" in buf:
                    nl = buf.index(b"\n")
                    line = bytes(buf[:nl])
                    del buf[: nl + 1]
                    req = json.loads(line.decode("utf-8"))
                    method = req["method"]
                    received_order.append(method)
                    if method == "oar.prompt":
                        prompt_started.set()
                        interrupted = control_seen.wait(timeout=2.0)
                        resp = {"ok": True, "request_id": req["request_id"],
                                "result": {"kind": "interrupted" if interrupted else "ended"}}
                    elif method == f"oar.{control_method}":
                        control_seen.set()
                        resp = {"ok": True, "request_id": req["request_id"], "result": {"outcome": {"kind": "accepted"}}}
                    else:
                        resp = {"ok": True, "request_id": req["request_id"], "result": {"ok": True}}
                    conn.sendall((json.dumps(resp) + "\n").encode("utf-8"))

    def accept_loop() -> None:
        server_sock.settimeout(0.2)
        while not stop_event.is_set():
            try:
                conn, _ = server_sock.accept()
            except TimeoutError:
                continue
            except OSError:
                return
            threading.Thread(target=handle_conn, args=(conn,), daemon=True).start()

    accept_thread = threading.Thread(target=accept_loop, daemon=True)
    accept_thread.start()
    client = OarSessionClient(runtime_dir=tmp_path / "oar-live", timeout_seconds=5.0)
    client._endpoint = OarHostEndpoint(
        host="127.0.0.1",
        port=port,
        auth_nonce=token,
        pid=os.getpid(),
        fingerprint="f" * 64,
        info_path=tmp_path / "oar-live" / "locator.json",
    )
    prompt_result: dict[str, object] = {}

    def run_prompt() -> None:
        prompt_result.update(client.prompt({"session_key": "s1", "input": "slow"}))

    try:
        t = threading.Thread(target=run_prompt)
        t.start()
        assert prompt_started.wait(timeout=3.0)
        controlled = client.shutdown() if control_method == "shutdown" else getattr(client, control_method)("s1")
        assert controlled["outcome"] == {"kind": "accepted"}
        t.join(timeout=3.0)
        assert not t.is_alive()
        assert prompt_result["kind"] == "interrupted"
        assert received_order[:2] == ["oar.prompt", f"oar.{control_method}"]
    finally:
        stop_event.set()
        client.close_transport()
        server_sock.close()


@pytest.mark.skipif(os.name == "nt", reason="POSIX permissions and symlink ownership test")
def test_oar_client_rejects_untrusted_runtime_directory_and_locator(tmp_path: Path) -> None:
    world_dir = tmp_path / "world-writable"
    world_dir.mkdir(mode=0o755)
    os.chmod(world_dir, 0o777)
    client = OarSessionClient(runtime_dir=world_dir)
    try:
        with pytest.raises(OarHostError) as exc:
            client.health()
        assert exc.value.code == "oar_runtime_dir_untrusted"
    finally:
        client.close_transport()

    # Private directory containing a symlink locator must also fail closed.
    priv_dir = tmp_path / "private-dir"
    priv_dir.mkdir(mode=0o700)
    os.chmod(priv_dir, 0o700)
    target = tmp_path / "attacker-locator.json"
    target.write_text("{}", encoding="utf-8")
    fp = oar_client._source_fingerprint()
    symlink_locator = priv_dir / f"oar-host-{fp[:16]}.json"
    symlink_locator.symlink_to(target)
    client2 = OarSessionClient(runtime_dir=priv_dir)
    try:
        with pytest.raises(OarHostError) as exc2:
            client2.health()
        assert exc2.value.code == "oar_locator_untrusted"
    finally:
        client2.close_transport()

    # Over-permissive regular locator file must also fail closed.
    symlink_locator.unlink()
    symlink_locator.write_text("{}", encoding="utf-8")
    os.chmod(symlink_locator, 0o644)
    client3 = OarSessionClient(runtime_dir=priv_dir)
    try:
        with pytest.raises(OarHostError) as exc3:
            client3.health()
        assert exc3.value.code == "oar_locator_untrusted"
    finally:
        client3.close_transport()


def test_oar_client_serializes_concurrent_daemon_startup(tmp_path: Path) -> None:
    runtime_dir = tmp_path / "concurrent-oar"
    clients = [OarSessionClient(runtime_dir=runtime_dir, idle_ms=30_000) for _ in range(4)]
    try:
        with ThreadPoolExecutor(max_workers=4) as pool:
            results = list(pool.map(lambda c: c.health(), clients))
        pids = {r["pid"] for r in results}
        assert len(pids) == 1, f"expected single shared daemon PID across concurrent clients, got {pids}"
        clients[0].shutdown()
    finally:
        for c in clients:
            c.close_transport()


def test_oar_source_fingerprint_tracks_shared_control_plane_and_lockfile(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake_root = tmp_path / "repo"
    (fake_root / "loopx" / "control_plane" / "oar").mkdir(parents=True)
    (fake_root / "loopx" / "control_plane" / "coordination").mkdir(parents=True)
    oar_file = fake_root / "loopx" / "control_plane" / "oar" / "session_hub.ts"
    shared_file = fake_root / "loopx" / "control_plane" / "coordination" / "sqlite_authority_store.ts"
    contract_file = fake_root / "loopx" / "control_plane" / "turn_transaction_contract.json"
    contract_file.write_text('{"phases":["host_execute"]}', encoding="utf-8")
    pkg_file = fake_root / "package.json"
    lock_file = fake_root / "package-lock.json"
    oar_file.write_text("export const a = 1;\n", encoding="utf-8")
    shared_file.write_text("export class SqliteAuthorityStore {}\n", encoding="utf-8")
    pkg_file.write_text('{"name":"loopx"}\n', encoding="utf-8")
    lock_file.write_text('{"lockfileVersion":3}\n', encoding="utf-8")

    monkeypatch.setattr(oar_client, "_repo_root", lambda: fake_root)
    fp1 = oar_client._source_fingerprint()

    shared_file.write_text("export class SqliteAuthorityStore { v = 2; }\n", encoding="utf-8")
    fp2 = oar_client._source_fingerprint()
    assert fp2 != fp1

    lock_file.write_text('{"lockfileVersion":3,"packages":{}}\n', encoding="utf-8")
    fp3 = oar_client._source_fingerprint()
    assert fp3 != fp2

    contract_file.write_text('{"phases":["host_execute","validation"]}', encoding="utf-8")
    fp4 = oar_client._source_fingerprint()
    assert fp4 != fp3

    helper = fake_root / "loopx" / "control_plane" / "runtime" / "private_permissions.py"
    helper.parent.mkdir()
    helper.write_text("pass\n", encoding="utf-8")
    fp5 = oar_client._source_fingerprint()
    assert fp5 != fp4
    helper.write_text("# changed ACL contract\n", encoding="utf-8")
    assert oar_client._source_fingerprint() != fp5


@pytest.mark.skipif(os.name == "nt", reason="POSIX shutdown signals")
@pytest.mark.parametrize("shutdown_signal", [signal.SIGTERM, signal.SIGINT])
def test_oar_shutdown_signal_aborts_active_prompt_before_draining_requests(
    tmp_path: Path, shutdown_signal: signal.Signals,
) -> None:
    client = OarSessionClient(runtime_dir=tmp_path / "oar-signal", allow_scripted_runtime=True)
    opened = client.open_session({
        "runtime_id": "scripted", "cwd": str(tmp_path),
        "scripted_turns": [{"delayMs": 30_000, "text": "must be interrupted"}],
    })
    session_key = str(opened["session_key"])
    endpoint = client._endpoint
    assert endpoint is not None
    exited = False
    errors: list[Exception] = []

    def prompt() -> None:
        try:
            client.prompt_stream({"session_key": session_key, "input": "long task"}, timeout=35)
        except Exception as exc:
            errors.append(exc)

    worker = threading.Thread(target=prompt)
    worker.start()
    try:
        deadline = time.monotonic() + 3
        while True:
            status = client.read_records(session_key)["status"]
            if isinstance(status, dict) and status.get("kind") == "running":
                break
            assert time.monotonic() < deadline, "prompt never became active"
            time.sleep(0.01)

        os.kill(endpoint.pid, shutdown_signal)
        deadline = time.monotonic() + 3
        while time.monotonic() < deadline:
            waited, status = os.waitpid(endpoint.pid, os.WNOHANG)
            if waited == endpoint.pid:
                exited = True
                assert os.waitstatus_to_exitcode(status) == 0
                break
            time.sleep(0.01)
        assert exited, "shutdown waited for the running prompt instead of aborting it"
        assert not endpoint.info_path.exists(), "shutdown did not retire the daemon locator"
        worker.join(timeout=1)
        assert not worker.is_alive()
        assert errors, "closing the daemon must interrupt its outstanding prompt transport"
    finally:
        if not exited:
            try:
                os.kill(endpoint.pid, signal.SIGKILL)
                os.waitpid(endpoint.pid, 0)
            except ProcessLookupError:
                pass
        worker.join(timeout=3)
        client.close_transport()


def test_packaged_dependencies_own_fingerprint_without_scanning_types(tmp_path, monkeypatch):
    root = tmp_path / "installed"
    embedded = root / "loopx/control_plane/oar"
    package = embedded / "node_modules/@botiverse/oar"
    package.mkdir(parents=True)
    (embedded / "session_host_server.ts").write_text("export {};\n")
    manifest = embedded / "npm-runtime-manifest.json"
    manifest.write_text('{"inputs":{"package-lock.json":"original"}}')
    metadata = package / "package.json"
    metadata.write_text('{"version":"0.142.0"}')
    monkeypatch.setattr(oar_client, "_repo_root", lambda: root)
    assert oar_client.oar_package_manifest_path() == metadata
    original = oar_client._source_fingerprint()
    (package / "index.d.ts").write_text("export declare const ignored: string;\n")
    assert oar_client._source_fingerprint() == original
    manifest.write_text('{"inputs":{"package-lock.json":"updated"}}')
    assert oar_client._source_fingerprint() != original


def test_cold_archive_reconciles_a_crashed_owner_without_closing_a_live_peer(tmp_path: Path) -> None:
    db_path = tmp_path / "archive" / "sessions.sqlite"
    options = {"sessions_db_path": db_path, "allow_scripted_runtime": True}
    first = OarSessionClient(runtime_dir=tmp_path / "first", **options)
    peer = OarSessionClient(runtime_dir=tmp_path / "peer", **options)
    cold = OarSessionClient(runtime_dir=tmp_path / "cold", **options)
    session = {"runtimeId": "scripted", "cwd": str(tmp_path)}
    killed = False
    try:
        first.open_session({**session, "sessionKey": "lost"})
        peer.open_session({**session, "sessionKey": "retained"})
        first.prompt({"sessionKey": "lost", "input": "hello"})
        before = peer.list_persisted_sessions(status="open")
        assert {row["session_key"] for row in before["sessions"]} == {"lost", "retained"}
        pid = first.health()["pid"]
        os.kill(pid, signal.SIGTERM if os.name == "nt" else signal.SIGKILL)
        killed = True
        first.close_transport()
        assert cold.health()["active_sessions"] == 0
        opened = cold.list_persisted_sessions(status="open")
        assert [row["session_key"] for row in opened["sessions"]] == ["retained"]
        archived = cold.read_records("lost")
        assert archived["status"] == "closed"
        assert archived["records"]
        assert archived["persistence"]["degraded"] is None
        assert archived["persistence"]["failed_record_count"] is None
        assert peer.prompt({"sessionKey": "retained", "input": "still running"})["outcome"]["kind"] == "completed"
    finally:
        if not killed:
            first.shutdown()
        for client in (cold, peer):
            client.shutdown()
            client.close_transport()
        first.close_transport()


def test_daemon_environment_strips_host_and_hub_secrets(tmp_path: Path) -> None:
    env = oar_client._daemon_environment(
        auth_nonce="fresh-nonce",
        idle_ms=15_000,
        allow_scripted_runtime=True,
        sessions_db_path=tmp_path / "sessions.sqlite",
        legacy_chat_sessions_dir=tmp_path / "legacy",
        environ={
            "PATH": "/usr/bin",
            "LOOPX_OAR_HOST_TOKEN": "stale-token",
            "LOOPX_WORKBENCH_HUB_TOKEN": "workbench-hub-secret",
            "LOOPX_WORKBENCH_TOKEN": "workbench-secret",
            "LOOPX_WORKBENCH_OAR_CORE_TOKEN": "workbench-core-secret",
            "LOOPX_WORKBENCH_OAR_CORE_ENDPOINT": "http://127.0.0.1:9998",
            "LOOCHAT_HUB_TOKEN": "hub-secret",
            "CALLI_HUB_TOKEN": "calli-hub-secret",
            "LOOCHAT_TOKEN": "loochat-secret",
            "CALLI_TOKEN": "calli-secret",
            "LOOCHAT_OAR_CORE_TOKEN": "core-secret",
            "LOOCHAT_OAR_CORE_ENDPOINT": "http://127.0.0.1:9999",
            "SAFE_VAR": "keep-me",
        },
    )
    assert env["LOOPX_OAR_HOST_TOKEN"] == "fresh-nonce"
    assert env["LOOPX_OAR_HOST_IDLE_MS"] == "15000"
    assert env["LOOPX_OAR_ALLOW_SCRIPTED_RUNTIME"] == "1"
    assert env["SAFE_VAR"] == "keep-me"
    for secret_key in (
        "LOOPX_WORKBENCH_HUB_TOKEN",
        "LOOPX_WORKBENCH_TOKEN",
        "LOOPX_WORKBENCH_OAR_CORE_TOKEN",
        "LOOPX_WORKBENCH_OAR_CORE_ENDPOINT",
        "LOOCHAT_HUB_TOKEN",
        "CALLI_HUB_TOKEN",
        "LOOCHAT_TOKEN",
        "CALLI_TOKEN",
        "LOOCHAT_OAR_CORE_TOKEN",
        "LOOCHAT_OAR_CORE_ENDPOINT",
    ):
        assert secret_key not in env


def test_ensure_daemon_uses_temp_cwd_unlinked_stderr_and_sanitized_env(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    import tempfile
    from loopx.control_plane.runtime.node_probe import NodeProbe, NodeProbeOutcome

    captured_popen: dict[str, object] = {}

    class _ImmediateExitProc:
        pid = 999999
        returncode = 1

        def __init__(self, stderr_file: Any) -> None:
            self._stderr_file = stderr_file
            stderr_file.write(b"simulated startup diagnostic tail\n")
            stderr_file.flush()

        def poll(self) -> int:
            return self.returncode

        def kill(self) -> None:
            pass

        def wait(self, timeout: float | None = None) -> int:
            del timeout
            return self.returncode

    def _fake_popen(cmd: list[str], **kwargs: Any) -> _ImmediateExitProc:
        captured_popen["cmd"] = cmd
        captured_popen.update(kwargs)
        return _ImmediateExitProc(kwargs["stderr"])

    monkeypatch.setenv("LOOPX_WORKBENCH_HUB_TOKEN", "leaked-workbench-hub-token")
    monkeypatch.setenv("LOOPX_WORKBENCH_OAR_CORE_SECRET", "leaked-workbench-core-secret")
    monkeypatch.setenv("LOOCHAT_HUB_TOKEN", "leaked-hub-token")
    monkeypatch.setenv("CALLI_TOKEN", "leaked-calli-token")
    monkeypatch.setenv("LOOCHAT_OAR_CORE_SECRET", "leaked-core-secret")
    monkeypatch.setattr(
        oar_client,
        "probe_node",
        lambda **_kwargs: NodeProbe(NodeProbeOutcome.READY, "/fake/node", "24.21.0"),
    )
    monkeypatch.setattr(oar_client.subprocess, "Popen", _fake_popen)

    client = OarSessionClient(runtime_dir=tmp_path / "spawn-check")
    try:
        with pytest.raises(OarHostError) as exc_info:
            client.health()
        assert exc_info.value.code == "oar_host_startup_failed"
        assert "simulated startup diagnostic tail" in str(exc_info.value)
        assert captured_popen["cwd"] == tempfile.gettempdir()
        assert captured_popen["stderr"] is not subprocess.PIPE
        assert captured_popen["close_fds"] is True
        spawn_env = captured_popen["env"]
        assert isinstance(spawn_env, dict)
        assert "LOOPX_WORKBENCH_HUB_TOKEN" not in spawn_env
        assert "LOOPX_WORKBENCH_OAR_CORE_SECRET" not in spawn_env
        assert "LOOCHAT_HUB_TOKEN" not in spawn_env
        assert "CALLI_TOKEN" not in spawn_env
        assert "LOOCHAT_OAR_CORE_SECRET" not in spawn_env
        assert spawn_env["LOOPX_OAR_HOST_TOKEN"]
    finally:
        client.close_transport()


def test_default_runtime_dir_hashes_home_without_getuid_and_windows_locator_checks_private_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    import hashlib

    monkeypatch.delenv("LOOPX_OAR_HOST_DIR", raising=False)
    monkeypatch.delattr(oar_client.os, "getuid", raising=False)
    expected_hash = hashlib.sha256(str(Path.home()).encode("utf-8")).hexdigest()[:12]
    runtime_dir = oar_client._default_runtime_dir()
    assert runtime_dir.name == f"loopx-oar-host-{expected_hash}"
    assert runtime_dir.name != "loopx-oar-host-0"

    # Simulate win32 locator reading: require_private_path must run on parent,
    # pre-open path, and opened descriptor.
    locator_dir = tmp_path / "win-runtime"
    locator_dir.mkdir(mode=0o700)
    locator = locator_dir / "locator.json"
    locator.write_text(
        json.dumps({
            "schema_version": oar_client.OAR_HOST_INFO_SCHEMA,
            "fingerprint": "fp-win",
            "host": "127.0.0.1",
            "port": 12345,
            "token": "tok",
            "pid": 1234,
        }),
        encoding="utf-8",
    )
    checked_calls: list[tuple[Path, bool, bool]] = []

    def _spy_require_private(path: Path, *, directory: bool = False, descriptor: int | None = None) -> None:
        checked_calls.append((path, directory, descriptor is not None))

    monkeypatch.setattr(oar_client.sys, "platform", "win32")
    monkeypatch.setattr(oar_client, "require_private_path", _spy_require_private)
    endpoint = oar_client._read_locator(locator, "fp-win")
    assert endpoint is not None and endpoint.port == 12345
    assert checked_calls == [
        (locator_dir, True, False),
        (locator, False, False),
        (locator, False, True),
    ]

    def _reject_locator(path: Path, *, directory: bool = False, descriptor: int | None = None) -> None:
        del descriptor
        if not directory and path == locator:
            raise OSError("untrusted Windows DACL")

    monkeypatch.setattr(oar_client, "require_private_path", _reject_locator)
    with pytest.raises(OarHostError) as exc_info:
        oar_client._read_locator(locator, "fp-win")
    assert exc_info.value.code == "oar_locator_untrusted"


@pytest.mark.skipif(os.name == "nt", reason="POSIX atomic rename race test")
def test_read_locator_retries_atomic_replacement_and_still_fails_closed_on_untrusted(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    locator_dir = tmp_path / "oar-race"
    locator_dir.mkdir(mode=0o700)
    os.chmod(locator_dir, 0o700)
    locator = locator_dir / "oar-host-fp.json"
    old_payload = json.dumps({
        "schema_version": oar_client.OAR_HOST_INFO_SCHEMA,
        "fingerprint": "fp-race",
        "host": "127.0.0.1",
        "port": 11111,
        "token": "old-tok",
        "pid": 1111,
    })
    new_payload = json.dumps({
        "schema_version": oar_client.OAR_HOST_INFO_SCHEMA,
        "fingerprint": "fp-race",
        "host": "127.0.0.1",
        "port": 22222,
        "token": "new-tok",
        "pid": 2222,
    })
    locator.write_text(old_payload, encoding="utf-8")
    os.chmod(locator, 0o600)

    real_require = oar_client.require_private_path
    replaced = {"done": False}

    def _replace_once(path: Path, *, directory: bool = False, descriptor: int | None = None) -> None:
        if not directory and descriptor is not None and not replaced["done"]:
            replaced["done"] = True
            staged = locator_dir / "oar-host-fp.json.tmp"
            staged.write_text(new_payload, encoding="utf-8")
            os.chmod(staged, 0o600)
            os.replace(staged, locator)
        real_require(path, directory=directory, descriptor=descriptor)

    monkeypatch.setattr(oar_client, "require_private_path", _replace_once)
    monkeypatch.setattr(oar_client, "_LOCATOR_READ_RETRY_SLEEP_SECONDS", 0.0)
    endpoint = oar_client._read_locator(locator, "fp-race")
    assert endpoint is not None
    assert endpoint.port == 22222
    assert endpoint.auth_nonce == "new-tok"

    # Concurrent unlink between os.open and require_private_path returns None (retired).
    unlinked = {"done": False}

    def _unlink_once(path: Path, *, directory: bool = False, descriptor: int | None = None) -> None:
        if not directory and descriptor is not None and not unlinked["done"]:
            unlinked["done"] = True
            locator.unlink()
        real_require(path, directory=directory, descriptor=descriptor)

    monkeypatch.setattr(oar_client, "require_private_path", _unlink_once)
    assert oar_client._read_locator(locator, "fp-race") is None

    # Atomic replacement with an over-permissive 0644 file MUST still fail closed.
    locator.write_text(old_payload, encoding="utf-8")
    os.chmod(locator, 0o600)
    swapped_bad = {"done": False}

    def _replace_with_world_readable(path: Path, *, directory: bool = False, descriptor: int | None = None) -> None:
        if not directory and descriptor is not None and not swapped_bad["done"]:
            swapped_bad["done"] = True
            staged = locator_dir / "oar-host-fp.bad.tmp"
            staged.write_text(new_payload, encoding="utf-8")
            os.chmod(staged, 0o644)
            os.replace(staged, locator)
        real_require(path, directory=directory, descriptor=descriptor)

    monkeypatch.setattr(oar_client, "require_private_path", _replace_with_world_readable)
    with pytest.raises(OarHostError) as exc_bad:
        oar_client._read_locator(locator, "fp-race")
    assert exc_bad.value.code == "oar_locator_untrusted"

    # Continuous replacement beyond the bounded retry window MUST fail closed.
    locator.write_text(old_payload, encoding="utf-8")
    os.chmod(locator, 0o600)

    def _always_changed(path: Path, *, directory: bool = False, descriptor: int | None = None) -> None:
        if not directory and descriptor is not None:
            raise oar_client.PrivatePathChangedError("private IO path changed after open")
        real_require(path, directory=directory, descriptor=descriptor)

    monkeypatch.setattr(oar_client, "require_private_path", _always_changed)
    with pytest.raises(OarHostError) as exc_thrash:
        oar_client._read_locator(locator, "fp-race")
    assert exc_thrash.value.code == "oar_locator_untrusted"

    # Post-lstat / pre-fstat replacement window: os.open + path.lstat() complete on
    # the old inode, then os.replace publishes a new 0600 file before os.fstat(fd),
    # dropping opened.st_nlink to 0 while dev/ino still match the stale lstat.
    monkeypatch.setattr(oar_client, "require_private_path", real_require)
    post_lstat_payload = json.dumps({
        "schema_version": oar_client.OAR_HOST_INFO_SCHEMA,
        "fingerprint": "fp-race",
        "host": "127.0.0.1",
        "port": 33333,
        "token": "post-lstat-tok",
        "pid": 3333,
    })
    locator.write_text(old_payload, encoding="utf-8")
    os.chmod(locator, 0o600)
    real_fstat = os.fstat
    post_lstat_replaced = {"done": False}

    def _replace_after_lstat_before_fstat(fd: int) -> os.stat_result:
        if not post_lstat_replaced["done"]:
            post_lstat_replaced["done"] = True
            staged = locator_dir / "oar-host-fp.post-lstat.tmp"
            staged.write_text(post_lstat_payload, encoding="utf-8")
            os.chmod(staged, 0o600)
            os.replace(staged, locator)
        return real_fstat(fd)

    monkeypatch.setattr(os, "fstat", _replace_after_lstat_before_fstat)
    try:
        endpoint2 = oar_client._read_locator(locator, "fp-race")
    finally:
        monkeypatch.setattr(os, "fstat", real_fstat)
    assert endpoint2 is not None
    assert endpoint2.port == 33333
    assert endpoint2.auth_nonce == "post-lstat-tok"

    # Post-lstat / pre-fstat concurrent unlink MUST return None (retired).
    locator.write_text(old_payload, encoding="utf-8")
    os.chmod(locator, 0o600)
    post_lstat_unlinked = {"done": False}

    def _unlink_after_lstat_before_fstat(fd: int) -> os.stat_result:
        if not post_lstat_unlinked["done"]:
            post_lstat_unlinked["done"] = True
            locator.unlink()
        return real_fstat(fd)

    monkeypatch.setattr(os, "fstat", _unlink_after_lstat_before_fstat)
    try:
        assert oar_client._read_locator(locator, "fp-race") is None
    finally:
        monkeypatch.setattr(os, "fstat", real_fstat)

    # Post-lstat / pre-fstat replacement with a hard-linked file (st_nlink > 1)
    # MUST fail closed immediately with zero retries.
    locator.write_text(old_payload, encoding="utf-8")
    os.chmod(locator, 0o600)
    hardlink_sentinel = locator_dir / "hardlink-sentinel.json"
    hardlink_sentinel.write_text(post_lstat_payload, encoding="utf-8")
    os.chmod(hardlink_sentinel, 0o600)
    open_calls = {"count": 0}
    real_open = os.open

    def _counting_open(*args: object, **kwargs: object) -> int:
        open_calls["count"] += 1
        return real_open(*args, **kwargs)  # type: ignore[arg-type]

    swapped_hl = {"done": False}

    def _replace_with_hardlink_before_fstat(fd: int) -> os.stat_result:
        if not swapped_hl["done"]:
            swapped_hl["done"] = True
            staged_hl = locator_dir / "oar-host-fp.hl.tmp"
            os.link(hardlink_sentinel, staged_hl)
            os.replace(staged_hl, locator)
        return real_fstat(fd)

    monkeypatch.setattr(os, "open", _counting_open)
    monkeypatch.setattr(os, "fstat", _replace_with_hardlink_before_fstat)
    try:
        with pytest.raises(OarHostError) as exc_hl:
            oar_client._read_locator(locator, "fp-race")
        assert exc_hl.value.code == "oar_locator_untrusted"
        assert open_calls["count"] == 1
    finally:
        monkeypatch.setattr(os, "fstat", real_fstat)
        monkeypatch.setattr(os, "open", real_open)

    # Post-lstat / pre-fstat replacement with a symlink MUST fail closed immediately with zero retries.
    locator.unlink(missing_ok=True)
    locator.write_text(old_payload, encoding="utf-8")
    os.chmod(locator, 0o600)
    open_calls["count"] = 0
    swapped_sym = {"done": False}

    def _replace_with_symlink_before_fstat(fd: int) -> os.stat_result:
        if not swapped_sym["done"]:
            swapped_sym["done"] = True
            staged_sym = locator_dir / "oar-host-fp.sym.tmp"
            staged_sym.symlink_to(hardlink_sentinel)
            os.replace(staged_sym, locator)
        return real_fstat(fd)

    monkeypatch.setattr(os, "open", _counting_open)
    monkeypatch.setattr(os, "fstat", _replace_with_symlink_before_fstat)
    try:
        with pytest.raises(OarHostError) as exc_sym:
            oar_client._read_locator(locator, "fp-race")
        assert exc_sym.value.code == "oar_locator_untrusted"
        assert open_calls["count"] == 1
    finally:
        monkeypatch.setattr(os, "fstat", real_fstat)
        monkeypatch.setattr(os, "open", real_open)

    # Post-lstat / pre-fstat replacement with an over-permissive 0644 file MUST fail closed with zero retries.
    locator.unlink(missing_ok=True)
    locator.write_text(old_payload, encoding="utf-8")
    os.chmod(locator, 0o600)
    open_calls["count"] = 0
    swapped_0644 = {"done": False}

    def _replace_with_0644_before_fstat(fd: int) -> os.stat_result:
        if not swapped_0644["done"]:
            swapped_0644["done"] = True
            staged_bad = locator_dir / "oar-host-fp.0644.tmp"
            staged_bad.write_text(post_lstat_payload, encoding="utf-8")
            os.chmod(staged_bad, 0o644)
            os.replace(staged_bad, locator)
        return real_fstat(fd)

    monkeypatch.setattr(os, "open", _counting_open)
    monkeypatch.setattr(os, "fstat", _replace_with_0644_before_fstat)
    try:
        with pytest.raises(OarHostError) as exc_0644:
            oar_client._read_locator(locator, "fp-race")
        assert exc_0644.value.code == "oar_locator_untrusted"
        assert open_calls["count"] == 1
    finally:
        monkeypatch.setattr(os, "fstat", real_fstat)
        monkeypatch.setattr(os, "open", real_open)


@pytest.mark.skipif(os.name == "nt", reason="POSIX containment test")
def test_posix_shutdown_fallback_terminates_owned_daemon_and_avoids_reaped_pid_reuse(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    # 1. If RPC shutdown fails on POSIX, shutdown() still invokes containment fallback.
    client = OarSessionClient(runtime_dir=tmp_path / "posix-shutdown", allow_scripted_runtime=True)
    terminated_calls: list[bool] = []
    orig_terminate = client._containment.terminate_and_close

    def _spy_terminate(*, graceful: bool = False) -> None:
        terminated_calls.append(graceful)
        orig_terminate(graceful=graceful)

    monkeypatch.setattr(client._containment, "terminate_and_close", _spy_terminate)
    try:
        client.health()
        monkeypatch.setattr(
            client,
            "_call_control",
            lambda method, *_args, **_kwargs: (_ for _ in ()).throw(
                OarHostError("transport_lost", f"{method} failed")
            ),
        )
        with pytest.raises(OarHostError, match="oar.shutdown failed"):
            client.shutdown()
        assert terminated_calls == [False]
    finally:
        client.close_transport()

    # 2. If a POSIX daemon already exited, containment never calls os.killpg on a recycled PID.
    killpg_calls: list[tuple[int, int]] = []
    monkeypatch.setattr(oar_client.os, "killpg", lambda pgid, sig: killpg_calls.append((pgid, int(sig))))

    class _AlreadyExitedProc:
        pid = 77777

        def poll(self) -> int:
            return 0

    containment = oar_client._OarDaemonContainment(platform_name="posix")
    containment.attach(_AlreadyExitedProc())  # type: ignore[arg-type]
    containment.terminate_and_close(graceful=False)
    assert killpg_calls == []


def test_oar_client_is_garbage_collectible_without_atexit_leak(tmp_path: Path) -> None:
    import gc
    import weakref

    client = OarSessionClient(runtime_dir=tmp_path / "gc-client")
    ref = weakref.ref(client)
    del client
    gc.collect()
    assert ref() is None


@pytest.mark.parametrize("method", ["oar.open_session", "oar.compact", "oar.prompt"])
def test_executor_wait_outlives_control_budget_without_blocking_shared_channel(tmp_path, method):
    client = OarSessionClient(runtime_dir=tmp_path, timeout_seconds=0.1)
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        listener.listen()
        listener.settimeout(2)
        client._endpoint = OarHostEndpoint("127.0.0.1", listener.getsockname()[1], "tok", os.getpid(),
                                           "f" * 64, tmp_path / "locator.json")

        def reply():
            conn, _ = listener.accept()
            with conn, conn.makefile("rb") as stream:
                frame = json.loads(stream.readline())
                time.sleep(0.6)
                conn.sendall((json.dumps({"request_id": frame["request_id"], "ok": True,
                                          "result": {"method": frame["method"]}}) + "\n").encode())

        worker = threading.Thread(target=reply, daemon=True)
        worker.start()
        with client._lock:
            if method == "oar.compact":
                result = client.compact("s")
            elif method == "oar.prompt":
                result = client.prompt({})
            else:
                result = client.open_session({})
        assert result == {"method": method}
        worker.join(2)
        assert not worker.is_alive()
    client.close_transport()


def test_exchange_always_bounds_lock_wait_and_compact_scales_socket_timeout(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = OarSessionClient(runtime_dir=tmp_path / "timeouts", timeout_seconds=0.1)
    client._endpoint = OarHostEndpoint(
        host="127.0.0.1",
        port=1,
        auth_nonce="tok",
        pid=os.getpid(),
        fingerprint="f" * 64,
        info_path=tmp_path / "timeouts" / "locator.json",
    )
    client._lock.acquire()
    try:
        started = time.monotonic()
        with pytest.raises(TimeoutError, match="transport"):
            client.call("oar.list_sessions")
        assert time.monotonic() - started < 1.5
    finally:
        client._lock.release()

    # _timed_cleanup acquires _endpoint_lock with bounded timeout.
    client._endpoint_lock.acquire()
    try:
        started = time.monotonic()
        with pytest.raises(TimeoutError, match="transport"):
            client.abort("s1", timeout=0.05)
        assert time.monotonic() - started < 1.5
    finally:
        client._endpoint_lock.release()

    # Only an explicit compact deadline adds a socket budget.
    recorded_timeouts: list[float | None] = []
    monkeypatch.setattr(
        client,
        "call",
        lambda _method, _params=None, *, timeout=None, **_kw: (recorded_timeouts.append(timeout) or {}),
    )
    client.compact("s1")
    client.compact("s1", timeout_ms=10_000)
    client.compact("s1", timeout_ms=90_000)
    assert recorded_timeouts == [None, 60.0, 105.0]
    client.close_transport()


def test_run_guarded_turn_retries_no_active_turn_with_turn_id_and_surfaces_abort_errors(
    tmp_path: Path,
) -> None:
    from loopx.hosts.oar_deadline import OarTurnDeadline

    # 1. Pre-allocated turn_id + no_active_turn TCP race retry -> surfaces admission error cleanly.
    stream_released = threading.Event()
    abort_calls: list[tuple[str, str | None]] = []
    sent_turn_ids: list[str] = []

    class _RaceClient:
        def prompt_stream(self, params: Any, *, timeout: float | None = None, launch_guard: Any = None, **_kw: Any) -> dict[str, object]:
            assert timeout is not None and 15.0 < timeout <= 25.0
            with launch_guard():
                resolved = params() if callable(params) else params
                sent_turn_ids.append(str(resolved.get("turn_id") or ""))
                assert 0 < int(resolved["timeoutMs"]) <= 10_000
            stream_released.wait(5.0)
            return {"kind": "interrupted", "outcome": {"kind": "aborted"}}

        def abort(self, session_key: str, *, expected_turn_id: str | None = None, timeout: float | None = None) -> dict[str, object]:
            del timeout
            abort_calls.append((session_key, expected_turn_id))
            if len(abort_calls) < 3:
                return {"outcome": {"kind": "rejected", "code": "no_active_turn"}}
            stream_released.set()
            return {"outcome": {"kind": "accepted"}}

    checks = 0

    def _stop_on_second_check() -> None:
        nonlocal checks
        checks += 1
        if checks >= 2:
            raise RuntimeError("goal_paused_during_race")

    with pytest.raises(RuntimeError, match="goal_paused_during_race"):
        oar_client.run_guarded_oar_turn(
            _RaceClient(),
            "sess-race",
            {"sessionKey": "sess-race", "input": "work"},
            deadline=OarTurnDeadline(10.0),
            check_running=_stop_on_second_check,
            check_interval=0.02,
            abort_retry_timeout=2.0,
        )
    assert len(sent_turn_ids) == 1 and sent_turn_ids[0].startswith("oar-turn-")
    assert len(abort_calls) == 3
    assert all(call == ("sess-race", sent_turn_ids[0]) for call in abort_calls)

    # 2. OSError / TimeoutError from abort() is NEVER silently swallowed.
    for abort_exc in (OSError("control socket dropped"), TimeoutError("control abort timed out")):
        unblock = threading.Event()
        err_checks = 0

        class _BrokenAbortClient:
            def prompt_stream(self, params: Any, *, launch_guard: Any = None, **_kw: Any) -> dict[str, object]:
                with launch_guard():
                    if callable(params):
                        params()
                unblock.wait(2.0)
                return {"kind": "ended", "outcome": {"kind": "completed"}, "text": "stale"}

            def abort(self, _key: str, *, expected_turn_id: str | None = None, timeout: float | None = None) -> dict[str, object]:
                del expected_turn_id, timeout
                unblock.set()
                raise abort_exc

        def _fail_second() -> None:
            nonlocal err_checks
            err_checks += 1
            if err_checks >= 2:
                raise RuntimeError("goal_stopped")

        with pytest.raises(OarHostError) as caught:
            oar_client.run_guarded_oar_turn(
                _BrokenAbortClient(),
                "sess-broken",
                {"sessionKey": "sess-broken", "input": "work"},
                check_running=_fail_second,
                check_interval=0.02,
            )
        assert caught.value.code == "oar_abort_unconfirmed"
        assert caught.value.__cause__ is abort_exc

    # 3. End-to-end against real daemon: +15s socket grace margin receives structured timeout frame.
    real_client = OarSessionClient(runtime_dir=tmp_path / "guarded-e2e", allow_scripted_runtime=True)
    try:
        opened = real_client.open_session({
            "runtimeId": "scripted",
            "cwd": str(tmp_path),
            "scriptedTurns": [{"delayMs": 1_500, "text": "too slow"}],
        })
        result = real_client.run_guarded_turn(
            str(opened["session_key"]),
            {"sessionKey": opened["session_key"], "input": "slow task"},
            deadline=OarTurnDeadline(0.25),
        )
        assert result["kind"] == "interrupted"
        assert result.get("interrupted_by") == "timeout"
        real_client.close_session(str(opened["session_key"]))
    finally:
        real_client.shutdown()
        real_client.close_transport()


def test_oar_client_locator_validation_and_token_rotation_and_multiline_burst(tmp_path: Path) -> None:
    import socket as sock_mod
    import threading as thr_mod

    # 1. _read_locator property matrix: reject bools, invalid ports/pids, empty tokens, non-loopback hosts.
    fp = "a" * 64
    valid_base = {
        "schema_version": oar_client.OAR_HOST_INFO_SCHEMA,
        "fingerprint": fp,
        "host": "127.0.0.1",
        "port": 12345,
        "token": "secret-tok",
        "pid": 4242,
    }
    bad_mutations = [
        {"port": True},
        {"pid": True},
        {"port": 0},
        {"port": 70000},
        {"pid": 0},
        {"token": "   "},
        {"host": "0.0.0.0"},
        {"host": "169.254.169.254"},
    ]
    for idx, mut in enumerate(bad_mutations):
        info = tmp_path / f"loc-{idx}.json"
        info.write_text(json.dumps({**valid_base, **mut}), encoding="utf-8")
        if os.name != "nt":
            os.chmod(info, 0o600)
        assert oar_client._read_locator(info, fp) is None, f"mutation {mut} must be rejected"

    good_info = tmp_path / "loc-good.json"
    good_info.write_text(json.dumps(valid_base), encoding="utf-8")
    if os.name != "nt":
        os.chmod(good_info, 0o600)
    assert oar_client._read_locator(good_info, fp) is not None

    # 2. Same-port token rotation: unauthorized invalidates cached _endpoint and recovers on next call.
    #    Also verify multi-line valid burst >16 MiB total & mismatched request_id rejection.
    expected_token = {"value": "tok-v1"}
    send_mismatched_rid = {"flag": False}
    srv = sock_mod.socket(sock_mod.AF_INET, sock_mod.SOCK_STREAM)
    srv.setsockopt(sock_mod.SOL_SOCKET, sock_mod.SO_REUSEADDR, 1)
    srv.bind(("127.0.0.1", 0))
    srv.listen(8)
    port = srv.getsockname()[1]
    stop = thr_mod.Event()

    def _serve() -> None:
        srv.settimeout(0.2)
        while not stop.is_set():
            try:
                conn, _ = srv.accept()
            except TimeoutError:
                continue
            except OSError:
                break
            with conn:
                conn.settimeout(2.0)
                buf = bytearray()
                conn_closed = False
                while not stop.is_set() and not conn_closed:
                    try:
                        chunk = conn.recv(65536)
                    except (TimeoutError, OSError):
                        break
                    if not chunk:
                        break
                    buf.extend(chunk)
                    while b"\n" in buf:
                        nl = buf.index(b"\n")
                        line = bytes(buf[:nl])
                        del buf[: nl + 1]
                        req = json.loads(line.decode("utf-8"))
                        rid = "wrong-rid" if send_mismatched_rid["flag"] else req.get("request_id")
                        if req.get("token") != expected_token["value"]:
                            resp = {"ok": False, "request_id": rid, "error": {"code": "unauthorized", "message": "rotated"}}
                            conn.sendall((json.dumps(resp) + "\n").encode("utf-8"))
                            conn_closed = True
                            break
                        resp = {"ok": True, "request_id": rid, "result": {"tok": expected_token["value"]}}
                        conn.sendall((json.dumps(resp) + "\n").encode("utf-8"))

    t = thr_mod.Thread(target=_serve, daemon=True)
    t.start()
    runtime_dir = tmp_path / "rot-dir"
    runtime_dir.mkdir(mode=0o700)
    client = OarSessionClient(runtime_dir=runtime_dir)
    try:
        ep1 = oar_client.OarHostEndpoint("127.0.0.1", port, "tok-v1", os.getpid(), fp, runtime_dir / "loc.json")
        ep2 = oar_client.OarHostEndpoint("127.0.0.1", port, "tok-v2", os.getpid(), fp, runtime_dir / "loc.json")
        client._ensure_daemon = lambda **_: ep2  # type: ignore[method-assign]
        client._endpoint = ep1
        assert client.call("oar.health")["tok"] == "tok-v1"

        # Rotate token on the SAME port -> unauthorized must clear client._endpoint so next call picks up ep2!
        expected_token["value"] = "tok-v2"
        with pytest.raises(OarHostError) as unauth:
            client.call("oar.health")
        assert unauth.value.code == "unauthorized"
        assert client._endpoint is None
        assert client.call("oar.health")["tok"] == "tok-v2"

        # Mismatched request_id must fail closed with invalid_response.
        send_mismatched_rid["flag"] = True
        with pytest.raises(OarHostError) as mismatch:
            client.call("oar.health")
        assert mismatch.value.code == "invalid_response"
    finally:
        stop.set()
        client.close_transport()
        srv.close()
        t.join(timeout=2.0)

    # 3. _read_line_from handles two valid 9 MiB frames in one 18 MiB burst without tripping _MAX_RESPONSE_BYTES.
    s_client, s_server = sock_mod.socketpair()
    try:
        frame1 = (json.dumps({"ok": True, "pad": "a" * (9 * 1024 * 1024)}) + "\n").encode("utf-8")
        frame2 = (json.dumps({"ok": True, "pad": "b" * (9 * 1024 * 1024)}) + "\n").encode("utf-8")
        payload = frame1 + frame2

        def _feed() -> None:
            s_server.sendall(payload)
            s_server.close()

        feeder = thr_mod.Thread(target=_feed, daemon=True)
        feeder.start()
        buf = bytearray()
        line1 = OarSessionClient._read_line_from(s_client, buf, 5.0, None)
        line2 = OarSessionClient._read_line_from(s_client, buf, 5.0, None)
        feeder.join(timeout=5.0)
        assert len(line1) == len(frame1) - 1
        assert len(line2) == len(frame2) - 1
    finally:
        s_client.close()
        try:
            s_server.close()
        except OSError:
            pass
