from __future__ import annotations

import errno
import hashlib
import json
import os
import shutil
import signal
import socket
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace

import pytest
from runtime_retirement_diagnostics import (
    failure_trace, file_state, observe_copied_runtime, reap_copied_runtime, trace_events,
)

from loopx.control_plane import effect_runtime
from loopx.control_plane.coordination.runtime_shadow import (
    RUNTIME_SHADOW_CONFIG_SCHEMA_VERSION,
    bootstrap_coordination_runtime_shadow,
    build_runtime_shadow_source_snapshot,
    inspect_coordination_runtime_shadow,
    read_coordination_runtime_shadow_todo_candidate,
    rollback_coordination_runtime_shadow,
)
from loopx.control_plane.runtime import private_permissions


_TURN_KEY = "sha256:" + "a" * 64
_TODO_ID = "todo_fixture0001"


def test_network_disabled_codex_tool_uses_pipes_only_by_default(monkeypatch):
    monkeypatch.delenv("LOOPX_EFFECT_RUNTIME_TRANSPORT", raising=False)
    monkeypatch.delenv("CODEX_THREAD_ID", raising=False)
    monkeypatch.setenv("CODEX_SANDBOX_NETWORK_DISABLED", "1")
    assert not effect_runtime._uses_stdio_runtime()
    monkeypatch.setenv("CODEX_THREAD_ID", "fixture")
    assert effect_runtime._uses_stdio_runtime() is (os.name == "posix")
    monkeypatch.setenv("LOOPX_EFFECT_RUNTIME_TRANSPORT", "tcp")
    assert not effect_runtime._uses_stdio_runtime()
    monkeypatch.delenv("LOOPX_EFFECT_RUNTIME_TRANSPORT")
    monkeypatch.delenv("CODEX_SANDBOX_NETWORK_DISABLED")
    assert not effect_runtime._uses_stdio_runtime()


@pytest.mark.parametrize(
    ("replacement", "owns_group"),
    [
        pytest.param(False, os.name == "posix", id="no-replacement-group"),
        pytest.param(True, False, id="replacement-no-group"),
    ],
)
def test_fixture_shutdown_waits_for_process_exit_after_locator_turnover(
    tmp_path, monkeypatch, replacement, owns_group,
):
    locator = tmp_path / "runtime.json"
    if replacement:
        locator.write_text(json.dumps({"token": "replacement"}))
    monkeypatch.setattr(effect_runtime, "_request_with_info", lambda *a, **kw: {})
    with subprocess.Popen(
        [sys.executable, "-c", "import time; print('ready',flush=True); time.sleep(60)"],
        stdout=subprocess.PIPE, text=True, start_new_session=owns_group,
    ) as process:
        try:
            assert process.stdout.readline().strip() == "ready"
            info = {"pid": process.pid, "token": "original"}
            # Serving handoff remains enough for the operator's existing action.
            assert effect_runtime._stop_effect_runtime(
                locator, info, timeout=.05,
            )["status"] == "stopped"
            # Namespace disposal needs stronger evidence than locator turnover.
            assert effect_runtime._stop_effect_runtime(
                locator, info, timeout=.05, wait_for_process_exit=True,
            )["status"] == "shutdown_pending"
            assert process.poll() is None
            process.terminate()
            process.wait(timeout=5)
            assert effect_runtime._stop_effect_runtime(
                locator, info, timeout=.05, wait_for_process_exit=True,
            )["status"] == "stopped"
            if replacement:
                assert json.loads(locator.read_text()) == {"token": "replacement"}
        finally:
            if process.poll() is None:
                process.kill()
                process.wait()


@pytest.mark.skipif(sys.platform != "linux", reason="Linux thread-group leader exit")
def test_fixture_shutdown_waits_for_writer_after_thread_group_leader_exits(tmp_path, monkeypatch):
    witness = tmp_path / "written-after-stop"
    monkeypatch.setattr(effect_runtime, "_request_with_info", lambda *a, **kw: {})
    source = """
import ctypes, os, pathlib, sys, threading
def write_after_release():
    print('ready', flush=True)
    sys.stdin.readline()
    pathlib.Path(sys.argv[1]).write_text('worker can still write')
    os._exit(0)
threading.Thread(target=write_after_release).start()
ctypes.CDLL(None).pthread_exit(None)
"""
    with subprocess.Popen(
        [sys.executable, "-c", source, str(witness)],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True, start_new_session=True,
    ) as process:
        try:
            assert process.stdout.readline().strip() == "ready"
            state = Path(f"/proc/{process.pid}/stat")
            deadline = time.monotonic() + 5
            while state.read_text().rsplit(")", 1)[1].split()[0] != "Z":
                assert time.monotonic() < deadline, "thread-group leader did not exit"
                time.sleep(.01)
            info = {"pid": process.pid, "token": "original"}
            stopped = effect_runtime._stop_effect_runtime(
                tmp_path / "retired-locator", info, timeout=.1, wait_for_process_exit=True,
            )
            assert stopped["status"] == "shutdown_pending"
            assert effect_runtime._pid_is_alive(process.pid)
            process.stdin.write("release\n")
            process.stdin.flush()
            process.wait(timeout=5)
            assert witness.read_text() == "worker can still write"
            assert effect_runtime._stop_effect_runtime(
                tmp_path / "retired-locator", info, timeout=.1, wait_for_process_exit=True,
            )["status"] == "stopped"
        finally:
            if process.poll() is None:
                process.kill()
                process.wait(timeout=5)


def _effect_id(label: str) -> str:
    return f"fixture-goal:fixture-agent:{_TODO_ID}:{label}"


def _journal(effect_id: str) -> dict[str, object]:
    goal_id, agent_id, todo_id, turn_instance_id = effect_id.split(":", 3)
    return {
        "schema_version": "loopx_turn_journal_v0",
        "goal_id": goal_id,
        "turn_key": _TURN_KEY,
        "status": "in_progress",
        "completed_phases": [],
        "plan": {
            "turn_envelope": {
                "goal_id": goal_id,
                "agent_id": agent_id,
                "action": {"selected_todo": {"todo_id": todo_id}},
            },
            "transaction": {
                "turn_key": _TURN_KEY,
                "turn_instance_id": turn_instance_id,
                "settlement_plan": {
                    "schema_version": "quota_settlement_plan_v1",
                    "identity": {
                        "schema_version": "quota_settlement_identity_v0",
                        "effect_id": effect_id,
                        "goal_id": goal_id,
                        "agent_id": agent_id,
                        "todo_id": todo_id,
                        "turn_instance_id": turn_instance_id,
                    },
                },
            },
        },
    }


@pytest.mark.parametrize("occupied_with_directory", [True, False])
def test_read_info_distinguishes_directory_from_unreadable_runtime_metadata(
    tmp_path: Path,
    monkeypatch,
    occupied_with_directory: bool,
) -> None:
    info_path = tmp_path / "runtime-info"
    if occupied_with_directory:
        info_path.mkdir()
    else:
        info_path.write_text("{}", encoding="utf-8")

    original_read_text = Path.read_text

    def deny_read(path: Path, *args, **kwargs):
        if path == info_path:
            raise PermissionError("synthetic denied read")
        return original_read_text(path, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", deny_read)
    if occupied_with_directory:
        assert effect_runtime._read_info(info_path, fingerprint="fixture") is None
    else:
        with pytest.raises(effect_runtime.EffectRuntimeHostPermissionError):
            effect_runtime._read_info(info_path, fingerprint="fixture")


def test_read_info_retries_transient_runtime_locator_permission_error(
    tmp_path: Path,
    monkeypatch,
) -> None:
    info_path = tmp_path / "runtime-info"
    payload = {
        "schema_version": effect_runtime.EFFECT_RUNTIME_INFO_SCHEMA_VERSION,
        "fingerprint": "fixture",
        "host": "127.0.0.1",
        "port": 1234,
        "token": "runtime-token",
        "pid": os.getpid(),
    }
    info_path.write_text(json.dumps(payload), encoding="utf-8")
    original_read_text = Path.read_text
    attempts = 0

    def deny_once(path: Path, *args, **kwargs):
        nonlocal attempts
        if path == info_path:
            attempts += 1
            if attempts == 1:
                raise PermissionError("synthetic transient locator read denial")
        return original_read_text(path, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", deny_once)

    assert effect_runtime._read_info(info_path, fingerprint="fixture") == payload
    assert attempts == 2


def _raw_runtime_response(
    info: dict[str, object],
    payload: bytes,
) -> dict[str, object]:
    response = b""
    with socket.create_connection(
        (str(info["host"]), int(info["port"])), timeout=2
    ) as connection:
        connection.settimeout(2)
        connection.sendall(payload)
        while b"\n" not in response:
            chunk = connection.recv(64 * 1024)
            if not chunk:
                break
            response += chunk
    decoded = json.loads(response.split(b"\n", 1)[0])
    assert isinstance(decoded, dict)
    return decoded


def test_runtime_pid_liveness_delegates_to_shared_non_signaling_probe(
    monkeypatch,
) -> None:
    calls: list[object] = []

    def probe(pid: object) -> bool:
        calls.append(pid)
        return True

    monkeypatch.setattr(effect_runtime, "process_is_alive", probe)

    assert effect_runtime._pid_is_alive(1234) is True
    assert calls == [1234]


def test_default_runtime_request_budget_covers_typed_projection_calls(
    tmp_path: Path,
    monkeypatch,
) -> None:
    info = {"token": "fixture"}
    observed: list[tuple[str, float]] = []
    monkeypatch.setattr(effect_runtime, "_runtime_fingerprint_for_request", lambda: "fixture")
    monkeypatch.setattr(effect_runtime, "_runtime_info_path", lambda _: tmp_path / "runtime.json")
    monkeypatch.setattr(effect_runtime, "_read_info", lambda *_args, **_kwargs: info)

    def respond(_info: object, **kwargs: object) -> dict[str, object]:
        observed.append((str(kwargs["method"]), float(kwargs["timeout"])))
        return {"result": {"ok": True}}

    monkeypatch.setattr(effect_runtime, "_request_with_info", respond)
    assert effect_runtime.effect_runtime_result("todo.succession.project", {}) == {"ok": True}
    assert effect_runtime.effect_runtime_request("scheduler.monitor_target.select", {}) == {
        "result": {"ok": True}
    }
    assert observed == [
        ("todo.succession.project", effect_runtime.DEFAULT_REQUEST_TIMEOUT_SECONDS),
        ("scheduler.monitor_target.select", effect_runtime.DEFAULT_REQUEST_TIMEOUT_SECONDS),
    ]
    assert effect_runtime.DEFAULT_REQUEST_TIMEOUT_SECONDS == 10.0


@pytest.mark.parametrize("method", [
    "collaboration.inbox.read", "quota.settlement.read", "runtime.run_context_retention.project",
    "quota.prior_host_turn_closeout.preflight",
    "todo.read", "quota.turn_envelope.evaluate", "goal.vision_checkpoint.evaluate",
    "turn_journal.find_instance", "turn_journal.find_instances",
    "turn_journal.find_settlement", "turn_journal.observed_capabilities",
    "turn_journal.write", "turn_journal.confirm",
])
@pytest.mark.parametrize(
    "transport",
    ["tcp", pytest.param("stdio", marks=pytest.mark.skipif(os.name == "nt", reason="stdio transport requires POSIX pipes"))],
)
def test_local_observations_separate_response_wait_from_dispatch(monkeypatch, method, transport):
    # Spy at the last common boundary, after both automatic and explicit transport selection.
    seen = []
    monkeypatch.setenv("LOOPX_EFFECT_RUNTIME_TRANSPORT", transport)
    if transport == "stdio" and os.name != "posix":
        with pytest.raises(effect_runtime.EffectRuntimeStartupError) as failure:
            effect_runtime.effect_runtime_result(method, {})
        assert failure.value.diagnostic_code == "unsupported_runtime_transport"
        return
    fixture_id = "fixture"
    monkeypatch.setattr(effect_runtime, "_runtime_fingerprint_for_request", lambda: fixture_id)
    monkeypatch.setattr(effect_runtime, "_runtime_info_for_request", lambda *_a, **_kw: {"token": fixture_id})
    pipe = SimpleNamespace(alive=True)
    monkeypatch.setattr(effect_runtime, "_stdio_runtime", SimpleNamespace(
        fingerprint=fixture_id, token=fixture_id, pipe=pipe,
    ))

    def respond(_info, **kw):
        assert (kw.get("pipe") is pipe) == (transport == "stdio")
        seen.append((kw["method"], kw["timeout"], kw.get("response_timeout")))
        return {"result": {}}

    monkeypatch.setattr(effect_runtime, "_request_with_info", respond)
    effect_runtime.effect_runtime_result(method, {})
    effect_runtime.effect_runtime_result(method, {}, timeout=2)
    effect_runtime.effect_runtime_result("quota.spend.commit", {})
    history = method.startswith("turn_journal.find_") or method == "turn_journal.observed_capabilities"
    assert seen == [
        (method, 10, 180 if history else effect_runtime.CANONICAL_AUTHORITY_WRITE_TIMEOUT_SECONDS),
        (method, 2, None), ("quota.spend.commit", 10, None),
    ]
    # Inbox can record deliveries and settlement can acknowledge a spend.
    # Waiting longer must not inherit the replay advice of a pure read.
    diagnostic = str(effect_runtime.EffectRuntimeResponseAmbiguous(method, timeout=2))
    assert ("may have committed" in diagnostic) == (method in {
        "collaboration.inbox.read", "quota.settlement.read", "turn_journal.write", "turn_journal.confirm",
    })


def test_local_read_does_not_renew_wait_for_each_tcp_fragment(monkeypatch):
    from loopx.control_plane.runtime import tcp_pool

    clock = SimpleNamespace(now=0)
    monkeypatch.setattr(tcp_pool, "time", SimpleNamespace(monotonic=lambda: clock.now))
    limits = []
    sent = []

    def receive(_size):
        clock.now += 4
        return b"x" if clock.now < 16 else b"\n"

    peer = SimpleNamespace(settimeout=limits.append, sendall=sent.append, recv=receive)
    with pytest.raises(TimeoutError):
        tcp_pool._read_single_frame(peer, b"read\n", 2, 128, response_timeout=10)
    assert limits == [2, 10, 6, 2]
    assert sent == [b"read\n"]


def test_local_read_rejects_eof_even_after_valid_json():
    from loopx.control_plane.runtime import tcp_pool

    fragments = iter([b"{}", b""])
    peer = SimpleNamespace(settimeout=lambda _: None, sendall=lambda _: None, recv=lambda _: next(fragments))
    with pytest.raises(ConnectionError, match="Incomplete"):
        tcp_pool._read_single_frame(peer, b"read\n", 2, 128, response_timeout=10)


def _shut_down_runtime():
    return effect_runtime.effect_runtime_result(
        "runtime.shutdown",
        {},
        retry_safe=False,
    )


@pytest.fixture(scope="module")
def _shared_effect_runtime_dir(tmp_path_factory):
    """Module-scoped healthy TCP runtime for tests that do not mutate server lifecycle."""
    runtime_dir = tmp_path_factory.mktemp("shared-effect-runtime")
    mp = pytest.MonkeyPatch()
    mp.setattr(effect_runtime, "_runtime_dir", lambda: runtime_dir)
    mp.setenv("LOOPX_EFFECT_RUNTIME_IDLE_MS", "60000")
    mp.setenv("LOOPX_EFFECT_RUNTIME_TRANSPORT", "tcp")
    try:
        ping = effect_runtime.effect_runtime_result("runtime.ping", {})
        fingerprint = effect_runtime._runtime_fingerprint()
        info = effect_runtime._read_info(
            effect_runtime._runtime_info_path(fingerprint),
            fingerprint=fingerprint,
        )
        assert info is not None
        yield runtime_dir, ping, info
    finally:
        try:
            effect_runtime.effect_runtime_result("runtime.shutdown", {}, retry_safe=False)
        except Exception:
            pass
        mp.undo()


@pytest.fixture
def _shared_effect_runtime(_shared_effect_runtime_dir, monkeypatch):
    runtime_dir, ping, info = _shared_effect_runtime_dir
    monkeypatch.setattr(effect_runtime, "_runtime_dir", lambda: runtime_dir)
    monkeypatch.setenv("LOOPX_EFFECT_RUNTIME_IDLE_MS", "60000")
    monkeypatch.setenv("LOOPX_EFFECT_RUNTIME_TRANSPORT", "tcp")
    return runtime_dir, ping, info


def test_managed_runtime_is_reused_and_restart_safe_for_typed_write(
    tmp_path: Path,
    monkeypatch,
) -> None:
    runtime_dir = tmp_path / "runtime"
    monkeypatch.setattr(effect_runtime, "_runtime_dir", lambda: runtime_dir)
    monkeypatch.setenv("LOOPX_EFFECT_RUNTIME_IDLE_MS", "1000")

    first = effect_runtime.effect_runtime_result("runtime.ping", {})
    second = effect_runtime.effect_runtime_result("runtime.ping", {})
    assert first["pid"] == second["pid"]

    journal_path = tmp_path / "turn.json"
    effect_id = "goal:agent:todo:turn"
    payload = _journal(effect_id)
    committed = effect_runtime.effect_runtime_result(
        "turn_journal.write",
        {
            "path": str(journal_path),
            "journal": payload,
            "expected_effect_id": effect_id,
        },
    )
    assert committed["appended"] is True
    assert committed["replayed"] is False
    assert committed["effect_id"] == effect_id
    assert json.loads(journal_path.read_text(encoding="utf-8")) == payload

    _shut_down_runtime()
    deadline = time.monotonic() + 2
    while list(runtime_dir.glob("runtime-*.json")) and time.monotonic() < deadline:
        time.sleep(0.025)

    replayed = effect_runtime.effect_runtime_result(
        "turn_journal.write",
        {
            "path": str(journal_path),
            "journal": payload,
            "expected_effect_id": effect_id,
        },
    )
    assert replayed["appended"] is False
    assert replayed["replayed"] is True
    assert json.loads(journal_path.read_text(encoding="utf-8")) == payload

    _shut_down_runtime()


def test_response_timeout_keeps_live_runtime_locator_and_never_replays_write(
    tmp_path: Path,
    monkeypatch,
) -> None:
    runtime_dir = tmp_path / "runtime"
    runtime_dir.mkdir()
    fingerprint = "a" * 64
    monkeypatch.setattr(effect_runtime, "_runtime_dir", lambda: runtime_dir)
    monkeypatch.setattr(
        effect_runtime, "_runtime_fingerprint_for_request", lambda: fingerprint
    )
    monkeypatch.setattr(
        effect_runtime, "_start_runtime",
        lambda **_kwargs: pytest.fail("a response timeout must not start another server"),
    )
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        listener.listen()
        listener.settimeout(2)
        info_path = effect_runtime._runtime_info_path(fingerprint)
        info = {
            "schema_version": effect_runtime.EFFECT_RUNTIME_INFO_SCHEMA_VERSION,
            "fingerprint": fingerprint,
            "pid": os.getpid(),
            "host": "127.0.0.1",
            "port": listener.getsockname()[1],
            "token": "fixture-token",
        }
        info_path.write_text(json.dumps(info), encoding="utf-8")

        def serve_one() -> int:
            with listener.accept()[0] as connection:
                request = b""
                while b"\n" not in request:
                    request += connection.recv(4096)
                time.sleep(0.1)
                try:
                    connection.sendall(b'{}\n')
                except OSError:
                    pass
                return 1

        with ThreadPoolExecutor(max_workers=1) as executor:
            served = executor.submit(serve_one)
            with pytest.raises(effect_runtime.EffectRuntimeResponseAmbiguous) as error:
                effect_runtime.effect_runtime_request(
                    "coordination.local_authority.todo_terminal",
                    {"operation_id": "fixture-operation"},
                    timeout=0.02,
                )
            assert error.value.diagnostic_code == "runtime_response_ambiguous"
            assert served.result(timeout=2) == 1
        assert json.loads(info_path.read_text(encoding="utf-8")) == info


def test_old_server_close_cannot_remove_replacement_runtime_locator(
    tmp_path: Path,
    monkeypatch,
) -> None:
    runtime_dir = tmp_path / "runtime"
    monkeypatch.setattr(effect_runtime, "_runtime_dir", lambda: runtime_dir)
    monkeypatch.setenv("LOOPX_EFFECT_RUNTIME_IDLE_MS", "60000")
    effect_runtime.effect_runtime_result("runtime.ping", {})
    info_path = effect_runtime._runtime_info_path(effect_runtime._runtime_fingerprint())
    original = json.loads(info_path.read_text(encoding="utf-8"))
    replacement = {**original, "pid": os.getpid(), "token": "replacement-token"}
    info_path.write_text(json.dumps(replacement), encoding="utf-8")

    effect_runtime._request_with_info(
        original,
        request_id="shutdown-old-server",
        method="runtime.shutdown",
        params={},
        timeout=2,
    )
    deadline = time.monotonic() + 2
    while effect_runtime._pid_is_alive(original["pid"]) and time.monotonic() < deadline:
        time.sleep(0.025)
    assert json.loads(info_path.read_text(encoding="utf-8")) == replacement


def test_pre_send_connection_failure_does_not_remove_live_locator(
    tmp_path: Path,
    monkeypatch,
) -> None:
    runtime_dir = tmp_path / "runtime"
    runtime_dir.mkdir()
    fingerprint = "b" * 64
    monkeypatch.setattr(effect_runtime, "_runtime_dir", lambda: runtime_dir)
    monkeypatch.setattr(
        effect_runtime, "_runtime_fingerprint_for_request", lambda: fingerprint
    )
    monkeypatch.setattr(
        effect_runtime, "_start_runtime",
        lambda **_kwargs: pytest.fail("a live locator must not start a replacement"),
    )
    info_path = effect_runtime._runtime_info_path(fingerprint)
    info = {
        "schema_version": effect_runtime.EFFECT_RUNTIME_INFO_SCHEMA_VERSION,
        "fingerprint": fingerprint,
        "pid": os.getpid(),
        "host": "127.0.0.1",
        "port": 1,
        "token": "still-live",
    }
    info_path.write_text(json.dumps(info), encoding="utf-8")
    calls = 0

    def refuse_before_send(_info: object, **_kwargs: object) -> object:
        nonlocal calls
        calls += 1
        raise ConnectionRefusedError("fixture refused before send")

    monkeypatch.setattr(effect_runtime, "_request_with_info", refuse_before_send)
    with pytest.raises(effect_runtime.EffectRuntimeStartupError) as error:
        effect_runtime.effect_runtime_request("runtime.ping", {}, retry_safe=True)
    assert error.value.diagnostic_code == "runtime_request_failed"
    assert calls == 2
    assert json.loads(info_path.read_text(encoding="utf-8")) == info


def test_pre_send_connection_failure_waits_for_retiring_locator(
    tmp_path: Path,
    monkeypatch,
) -> None:
    fingerprint = "c" * 64
    retiring = {"token": "retiring"}
    replacement = {"token": "replacement"}
    observations = iter([retiring, retiring, None, None])
    requests = []

    monkeypatch.setattr(effect_runtime, "_runtime_dir", lambda: tmp_path)
    monkeypatch.setattr(
        effect_runtime, "_runtime_fingerprint_for_request", lambda: fingerprint
    )
    monkeypatch.setattr(
        effect_runtime,
        "_read_info",
        lambda *_args, **_kwargs: next(observations),
    )
    monkeypatch.setattr(
        effect_runtime,
        "_start_runtime",
        lambda **_kwargs: replacement,
    )
    monkeypatch.setattr(effect_runtime.time, "sleep", lambda _seconds: None)

    def request(info: object, **_kwargs: object) -> dict:
        requests.append(info)
        if info == retiring:
            raise ConnectionRefusedError("fixture retired before send")
        return {"result": {"ready": True}}

    monkeypatch.setattr(effect_runtime, "_request_with_info", request)

    assert effect_runtime.effect_runtime_result("runtime.ping", {}) == {"ready": True}
    assert requests == [retiring, replacement]


def test_retired_coordination_snapshot_mirror_is_rejected_across_runtime_boundary(
    tmp_path: Path,
    _shared_effect_runtime,
) -> None:
    goal = {
        "id": "shadow-goal",
        "coordination": {
            "runtime_shadow": {
                "enabled": True,
                "schema_version": RUNTIME_SHADOW_CONFIG_SCHEMA_VERSION,
                "provider": "file_v0",
            }
        },
    }
    request = {
        "schema_version": "loopx_coordination_runtime_shadow_commit_v0",
        "runtime_root": str(tmp_path / "state"),
        "goal_id": "shadow-goal",
        "operation_id": "todo-shadow:cross-runtime",
        "event_kind": "todo_claim",
        "source_version": "state:1",
        "projection": {
            "schema_version": "loopx_coordination_runtime_shadow_projection_v0",
            "goal_id": "shadow-goal",
            "todos": [
                {
                    "todo_id": "todo_cross_runtime",
                    "status": "open",
                    "claimed_by": "agent-a",
                }
            ],
            "leases": [],
        },
    }

    applied = effect_runtime.effect_runtime_result(
        "coordination.runtime_shadow.commit", request,
    )
    replayed = effect_runtime.effect_runtime_result(
        "coordination.runtime_shadow.commit", request,
    )
    read_candidate = read_coordination_runtime_shadow_todo_candidate(
        goal=goal,
        runtime_root=tmp_path / "state",
        goal_id="shadow-goal",
        todo_id="todo_cross_runtime",
        projection=request["projection"],
    )

    for result in (applied, replayed):
        assert result["status"] == "failed"
        assert result["reason_code"] == "legacy_lineage_read_only"
        assert result["primary_writeback_preserved"] is True
        assert result["decision_read_from_shadow"] is False
    assert read_candidate["read_candidate_qualified"] is False
    assert read_candidate["decision_read_from_shadow"] is False
    assert not (tmp_path / "state/authority-shadow/file-v0").exists()


def test_coordination_runtime_shadow_bootstrap_crosses_python_typescript_boundary(
    tmp_path: Path,
    _shared_effect_runtime,
) -> None:
    goal = {
        "id": "shadow-bootstrap-goal",
        "repo": str(tmp_path),
        "state_file": "ACTIVE_GOAL_STATE.md",
        "coordination": {
            "runtime_shadow": {
                "enabled": True,
                "schema_version": RUNTIME_SHADOW_CONFIG_SCHEMA_VERSION,
                "provider": "file_v0",
            }
        },
    }
    state_path = tmp_path / "ACTIVE_GOAL_STATE.md"
    state_path.write_text("---\ngoal_id: shadow-bootstrap-goal\nhandoff_mode: hard_lease\n---\n\n## Agent Todo\n\n"
        "- [ ] Preserve the existing Todo.\n"
        "  <!-- loopx:todo todo_id=todo_existing status=open -->\n", encoding="utf-8")
    registry_path = tmp_path / "registry.json"
    registry_path.write_text(json.dumps({"common_runtime_root": str(tmp_path / "state"), "goals": [goal]}), encoding="utf-8")
    projection, source_snapshot = build_runtime_shadow_source_snapshot(goal=goal, runtime_root=tmp_path / "state",
        state_path=state_path, registry_path=registry_path)
    request = {
        "goal": goal,
        "runtime_root": tmp_path / "state",
        "goal_id": "shadow-bootstrap-goal",
        "operation_id": "bootstrap:shadow-bootstrap-goal:state-1",
        "source_version": "state:1",
        "projection": projection,
        "source_snapshot": source_snapshot,
        "goal_ref": None,
    }

    applied = bootstrap_coordination_runtime_shadow(**request)
    replayed = bootstrap_coordination_runtime_shadow(**request)
    inspected = inspect_coordination_runtime_shadow(
        goal=goal,
        runtime_root=tmp_path / "state",
        goal_id="shadow-bootstrap-goal",
        projection=projection,
        source_snapshot=source_snapshot,
    )

    assert applied["status"] == "applied"
    assert applied["bootstrap_receipts_empty"] is True
    assert applied["cursor"] == "1"
    assert replayed["status"] == "replayed"
    assert inspected["status"] == "matched"
    assert inspected["decision_read_from_shadow"] is False

    rollback_request = {
        "goal": goal,
        "runtime_root": tmp_path / "state",
        "goal_id": "shadow-bootstrap-goal",
        "operation_id": (
            f"rollback:shadow-bootstrap-goal:{applied['provider_revision']}"
        ),
        "expected_provider_revision": str(applied["provider_revision"]),
        "source_snapshot": source_snapshot,
    }
    rolled_back = rollback_coordination_runtime_shadow(**rollback_request)
    rollback_replay = rollback_coordination_runtime_shadow(**rollback_request)
    after_rollback = inspect_coordination_runtime_shadow(
        goal=goal,
        runtime_root=tmp_path / "state",
        goal_id="shadow-bootstrap-goal",
        projection=projection,
        source_snapshot=source_snapshot,
    )

    assert rolled_back["status"] == "applied"
    assert rolled_back["archive_retained"] is True
    assert rollback_replay["status"] == "replayed"
    assert after_rollback["status"] == "missing"


def test_identical_release_does_not_reuse_a_retired_lazy_loader(
    tmp_path: Path, monkeypatch,
) -> None:
    """Copied releases have identical bytes, but different live module locations."""
    compile_cache = "enabled"
    source_root = effect_runtime._control_plane_root()
    roots = [tmp_path / name / "control_plane" for name in ("release # a", "release % b")]
    for relative in effect_runtime._runtime_source_files(source_root):
        for root in roots:
            target = root / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(source_root / relative, target)
    runtime = tmp_path / "runtime"
    monkeypatch.setattr(effect_runtime, "_runtime_dir", lambda: runtime)
    monkeypatch.setenv("LOOPX_EFFECT_RUNTIME_IDLE_MS", "60000")
    for name in ("NODE_COMPILE_CACHE", "NODE_DISABLE_COMPILE_CACHE", "NODE_V8_COVERAGE"):
        monkeypatch.delenv(name, raising=False)
    if compile_cache == "disabled":
        monkeypatch.setenv("NODE_DISABLE_COMPILE_CACHE", "1")
    original_info = None
    monkeypatch.setattr(effect_runtime, "_control_plane_root", lambda: roots[0])
    try:
        original_fingerprint = effect_runtime._runtime_fingerprint()
        original = effect_runtime.effect_runtime_result("runtime.ping", {})
        original_info = effect_runtime._read_info(
            effect_runtime._runtime_info_path(original_fingerprint),
            fingerprint=original_fingerprint,
        )
        assert original_info is not None
        # Simulate a cleaned installer candidate while its resident runtime lives.
        # No business owner has been loaded by the transport-only ping.
        shutil.rmtree(roots[0])
        monkeypatch.setattr(effect_runtime, "_control_plane_root", lambda: roots[1])
        replacement = effect_runtime.effect_runtime_result("runtime.ping", {})
        upgraded = effect_runtime.effect_runtime_result("coordination.authority_archive.manage", {
            "schema_version": "loopx_authority_archive_admin_request_v0",
            "action": "upgrade", "runtime_roots": [str(tmp_path / "authority")], "execute": True,
        })
        assert upgraded["status"] == "upgraded"
        assert upgraded["results"] == []
        assert upgraded["authority_changed"] is False
        assert not (tmp_path / "authority").exists()
        assert replacement["pid"] != original["pid"]
        assert effect_runtime._runtime_fingerprint() != original_fingerprint
        assert effect_runtime.effect_runtime_result("runtime.ping", {}) == replacement
    finally:
        if original_info is not None:
            effect_runtime._request_with_info(
                original_info, request_id="stop-retired-release", method="runtime.shutdown",
                params={}, timeout=5,
            )
        effect_runtime.restart_effect_runtime()


def test_runtime_decode_change_rotates_identity_and_starts_replacement(
    tmp_path: Path,
    monkeypatch,
    request,
) -> None:
    cleanup_delay = 0.6
    staged_root, captures = observe_copied_runtime(tmp_path, monkeypatch, request)
    runtime_dir = tmp_path / "runtime"
    monkeypatch.setattr(effect_runtime, "_runtime_dir", lambda: runtime_dir)
    monkeypatch.setenv("LOOPX_EFFECT_RUNTIME_IDLE_MS", "250")

    original_fingerprint = effect_runtime._runtime_fingerprint()
    original = effect_runtime.effect_runtime_result("runtime.ping", {})
    decoder = staged_root / "runtime_decode.ts"
    decoder.write_bytes(decoder.read_bytes() + b"\n// decoder-fingerprint-probe\n")
    replacement_fingerprint = effect_runtime._runtime_fingerprint()
    replacement = effect_runtime.effect_runtime_result("runtime.ping", {})

    assert replacement_fingerprint != original_fingerprint
    assert int(replacement["pid"]) != int(original["pid"])
    original_info = effect_runtime._runtime_info_path(original_fingerprint)
    replacement_info = effect_runtime._runtime_info_path(replacement_fingerprint)
    assert original_info != replacement_info
    assert replacement_info.exists()

    replacement_locator = effect_runtime._read_info(
        replacement_info, fingerprint=replacement_fingerprint,
    )
    assert replacement_locator is not None
    runtime_count = len(captures)
    time.sleep(cleanup_delay)
    shutdown_started = time.monotonic()
    # Cleanup owns this exact process. Rediscovery can race its 250 ms idle
    # retirement or start a third runtime merely to shut that new one down.
    effect_runtime._stop_effect_runtime(
        replacement_info, replacement_locator, timeout=2, wait_for_process_exit=True,
    )
    shutdown_acknowledged = time.monotonic()
    assert len(captures) == runtime_count, "cleanup must not start another runtime"
    deadline = time.monotonic() + 2
    while (
        original_info.exists() or replacement_info.exists()
    ) and time.monotonic() < deadline:
        time.sleep(0.025)
    try:
        assert not original_info.exists()
        assert not replacement_info.exists()
    except AssertionError:
        try:
            print("runtime retirement diagnostic: " + json.dumps({
                "shutdown_request_seconds": shutdown_started,
                "shutdown_ack_seconds": shutdown_acknowledged,
                "assertion_seconds": time.monotonic(),
                "deadline_seconds": deadline,
                "original_pid": int(original["pid"]),
                "replacement_pid": int(replacement["pid"]),
                "original": file_state(original_info, int(original["pid"])),
                "replacement": file_state(replacement_info, int(replacement["pid"])),
                "replacement_alive": effect_runtime._pid_is_alive(replacement["pid"]),
                "replacement_lock": file_state(Path(str(replacement_info) + ".ts-effect.lock"), int(replacement["pid"])),
                "events": failure_trace(captures),
                "event_clock": "performance.now milliseconds per PID; not aligned with Python monotonic seconds",
                "trace_limit": "first 16 KiB / last 64 events per stderr; shared-offset reads may race writes; later cleanup and Windows sharing unobserved",
            }))
        except Exception:
            # Diagnostics must never replace or suppress the original failure.
            pass
        raise


def test_snapshot_method_declaration_rotates_runtime_and_changes_eligibility(
    tmp_path: Path, monkeypatch, request,
) -> None:
    staged_root, _ = observe_copied_runtime(tmp_path, monkeypatch, request)
    monkeypatch.setattr(effect_runtime, "_runtime_dir", lambda: tmp_path / "runtime")
    source = tmp_path / "candidate"
    source.write_bytes(b"synthetic candidate")
    params = {"action": "probe", "components": [{"id": "code", "source_path": str(source)}]}
    original_fingerprint = effect_runtime._runtime_fingerprint()
    original = effect_runtime.effect_runtime_result("runtime.ping", {})
    observed = effect_runtime.effect_runtime_result(
        "runtime.checkpoint_artifacts", params, large_local_snapshot=True,
    )
    assert observed["source_witness"]["code"][0]["sha256"] == hashlib.sha256(source.read_bytes()).hexdigest()

    declaration = staged_root / "effect_runtime_snapshot_methods.json"
    methods = json.loads(declaration.read_text(encoding="utf-8"))
    methods.remove("runtime.checkpoint_artifacts")
    declaration.write_text(json.dumps(methods) + "\n", encoding="utf-8")
    assert effect_runtime._runtime_fingerprint() != original_fingerprint
    with pytest.raises(effect_runtime.EffectRuntimeRejected, match="snapshot transport is unavailable"):
        effect_runtime.effect_runtime_result(
            "runtime.checkpoint_artifacts", params, large_local_snapshot=True,
        )
    replacement = effect_runtime.effect_runtime_result("runtime.ping", {})
    assert replacement["pid"] != original["pid"]


def test_runtime_retirement_trace_filters_private_stderr() -> None:
    raw = b'private path/token\nloopx_fixture_retirement:{"event":{}}\nloopx_fixture_retirement:{"event":"lock_release_error","code":"EPERM","token":"private","path":"private","pid":12,"ms":1}\n'
    assert trace_events(raw) == [{"event": "lock_release_error", "pid": 12, "ms": 1, "code": "EPERM"}]


def test_runtime_retirement_trace_preserves_only_boolean_thread_identity() -> None:
    for main_thread in (True, False, "private", 1):
        payload = {"event": "kill_enter", "main_thread": main_thread, "token": "private"}
        raw = ("loopx_fixture_retirement:" + json.dumps(payload) + "\n").encode()
        expected = {"event": "kill_enter"}
        if type(main_thread) is bool:
            expected["main_thread"] = main_thread
        assert trace_events(raw) == [expected]


def test_runtime_request_trace_keeps_only_safe_system_error_fields() -> None:
    cases = [
        ({"code": "EISDIR", "syscall": "read", "errno": -21},
         {"code": "EISDIR", "syscall": "read", "errno": -21}),
        ({"code": "EINVAL", "syscall": "rename", "errno": -22},
         {"code": "EINVAL", "syscall": "rename", "errno": -22}),
        ({"code": "private-code", "syscall": "private/path", "errno": "private"},
         {"code": None, "syscall": None}),
        ({"code": "EPERM", "syscall": "open", "errno": True},
         {"code": "EPERM", "syscall": "open"}),
    ]
    for details, expected in cases:
        payload = {"event": "request_error", **details, "path": "private", "token": "private",
                   "message": "private", "stack": "private"}
        raw = ("loopx_fixture_retirement:" + json.dumps(payload) + "\n").encode()
        assert trace_events(raw) == [{"event": "request_error", **expected}]


def test_runtime_request_observation_preserves_error_payloads(tmp_path, monkeypatch, request) -> None:
    source = effect_runtime._control_plane_root() / "effect_runtime_errors.ts"
    root, _ = observe_copied_runtime(tmp_path, monkeypatch, request)
    script = '''
const rows = [];
for (const url of process.argv.slice(1)) {
  const m = await import(url);
  const boundary = new m.EffectRuntimeRequestError("safe detail");
  Object.defineProperty(boundary, "syscall", {get() {throw new Error("private getter");}});
  rows.push([
    m.effectRuntimeErrorPayload(boundary),
    m.effectRuntimeErrorPayload({code: "EISDIR", syscall: "read", errno: -21, path: "private"}),
    m.effectRuntimeErrorPayload(null),
  ]);
}
console.log(JSON.stringify(rows));
'''
    result = effect_runtime.subprocess.run([
        effect_runtime._node_executable(), "--input-type=module", "--eval", script,
        source.as_uri(), (root / "effect_runtime_errors.ts").as_uri(),
    ], capture_output=True, text=True, timeout=10)
    assert result.returncode == 0, result.stderr
    expected = [
        {"kind": "request_rejected", "code": "invalid_request", "message": "safe detail"},
        {"kind": "io_permanent", "code": "io_is_directory", "message": "Effect runtime filesystem operation failed"},
        {"kind": "internal_failure", "code": "unexpected_handler_error", "message": "Effect runtime handler failed unexpectedly"},
    ]
    assert json.loads(result.stdout) == [expected, expected]


def test_typed_write_rejects_cross_effect_overwrite(
    tmp_path: Path,
    _shared_effect_runtime,
) -> None:
    journal_path = tmp_path / "turn.json"
    first_effect_id = _effect_id("effect-one")
    second_effect_id = _effect_id("effect-two")
    first = _journal(first_effect_id)
    committed = effect_runtime.effect_runtime_result(
        "turn_journal.write",
        {
            "path": str(journal_path),
            "journal": first,
            "expected_effect_id": first_effect_id,
        },
    )

    try:
        effect_runtime.effect_runtime_result(
            "turn_journal.write",
            {
                "path": str(journal_path),
                "journal": _journal(second_effect_id),
                "expected_effect_id": second_effect_id,
            },
        )
    except effect_runtime.EffectRuntimeConflict as exc:
        assert "belongs to another settlement effect" in str(exc)
        assert exc.error_kind == "conflict"
        assert exc.diagnostic_code == "journal_effect_conflict"
    else:
        raise AssertionError("cross-effect overwrite must fail closed")
    assert json.loads(journal_path.read_text(encoding="utf-8")) == first

    successor = {
        **first,
        "completed_phases": ["host_execute", "typed_result"],
    }
    second = effect_runtime.effect_runtime_result(
        "turn_journal.write",
        {
            "path": str(journal_path),
            "journal": successor,
            "expected_effect_id": first_effect_id,
        },
    )
    assert committed["operation_id"] != second["operation_id"]
    assert json.loads(journal_path.read_text(encoding="utf-8")) == successor


def test_typed_write_serializes_conflicting_transitions_without_caller_cas(
    tmp_path: Path,
    _shared_effect_runtime,
) -> None:
    journal_path = tmp_path / "turn.json"
    effect_id = "goal:agent:todo:turn"
    initial = _journal(effect_id)
    effect_runtime.effect_runtime_result(
        "turn_journal.write",
        {
            "path": str(journal_path),
            "journal": initial,
            "expected_effect_id": effect_id,
        },
    )
    advanced = {
        **initial,
        "completed_phases": ["host_execute", "typed_result"],
    }
    effect_runtime.effect_runtime_result(
        "turn_journal.write",
        {
            "path": str(journal_path),
            "journal": advanced,
            "expected_effect_id": effect_id,
        },
    )
    first = {
        **advanced,
        "status": "stopped",
        "completed_phases": ["host_execute", "typed_result", "validation"],
    }
    second = {
        **advanced,
        "status": "failed",
        "receipt": {"turn_key": _TURN_KEY, "failed_phase": "validation"},
    }

    def commit(payload: dict[str, object]) -> dict[str, object] | RuntimeError:
        try:
            return effect_runtime.effect_runtime_result(
                "turn_journal.write",
                {
                    "path": str(journal_path),
                    "journal": payload,
                    "expected_effect_id": effect_id,
                },
            )
        except RuntimeError as exc:
            return exc

    with ThreadPoolExecutor(max_workers=2) as executor:
        outcomes = list(executor.map(commit, (first, second)))

    assert sum(isinstance(outcome, RuntimeError) for outcome in outcomes) == 1
    failure = next(outcome for outcome in outcomes if isinstance(outcome, RuntimeError))
    assert isinstance(failure, effect_runtime.EffectRuntimeConflict)
    assert failure.error_kind == "conflict"
    assert failure.diagnostic_code == "journal_transition_conflict"
    assert json.loads(journal_path.read_text(encoding="utf-8")) in (first, second)
    success = next(outcome for outcome in outcomes if isinstance(outcome, dict))
    assert success["appended"] is True
    assert success["replayed"] is False


def test_successive_same_effect_checkpoints_receive_distinct_operation_ids(
    tmp_path: Path,
    _shared_effect_runtime,
) -> None:
    journal_path = tmp_path / "turn.json"
    effect_id = _effect_id("successive-checkpoints")
    initial = _journal(effect_id)
    first = effect_runtime.effect_runtime_result(
        "turn_journal.write",
        {
            "path": str(journal_path),
            "journal": initial,
            "expected_effect_id": effect_id,
        },
    )
    successor = {
        **initial,
        "completed_phases": ["host_execute", "typed_result"],
    }
    second = effect_runtime.effect_runtime_result(
        "turn_journal.write",
        {
            "path": str(journal_path),
            "journal": successor,
            "expected_effect_id": effect_id,
        },
    )

    assert first["operation_id"] != second["operation_id"]
    assert json.loads(journal_path.read_text(encoding="utf-8")) == successor


def test_retry_safe_typed_write_recovers_after_unexpected_runtime_exit(
    tmp_path: Path,
    monkeypatch,
) -> None:
    runtime_dir = tmp_path / "runtime"
    monkeypatch.setattr(effect_runtime, "_runtime_dir", lambda: runtime_dir)
    monkeypatch.setenv("LOOPX_EFFECT_RUNTIME_IDLE_MS", "1000")

    original = effect_runtime.effect_runtime_result("runtime.ping", {})
    original_pid = int(original["pid"])
    os.kill(original_pid, signal.SIGTERM)
    time.sleep(0.1)

    journal_path = tmp_path / "turn.json"
    effect_id = "goal:agent:todo:crash-recovery"
    payload = _journal(effect_id)
    committed = effect_runtime.effect_runtime_result(
        "turn_journal.write",
        {
            "path": str(journal_path),
            "journal": payload,
            "expected_effect_id": effect_id,
        },
        retry_safe=True,
    )
    replacement = effect_runtime.effect_runtime_result("runtime.ping", {})

    assert committed["appended"] is True
    assert committed["replayed"] is False
    assert committed["effect_id"] == effect_id
    assert json.loads(journal_path.read_text(encoding="utf-8")) == payload
    assert replacement["pid"] != original_pid

    _shut_down_runtime()


def test_dead_runtime_metadata_is_replaced_after_host_restart(
    tmp_path: Path,
    monkeypatch,
) -> None:
    runtime_dir = tmp_path / "runtime"
    monkeypatch.setattr(effect_runtime, "_runtime_dir", lambda: runtime_dir)
    monkeypatch.setenv("LOOPX_EFFECT_RUNTIME_IDLE_MS", "1000")
    runtime_dir.mkdir()
    fingerprint = effect_runtime._runtime_fingerprint()
    info_path = effect_runtime._runtime_info_path(fingerprint)
    info_path.write_text(
        json.dumps(
            {
                "schema_version": effect_runtime.EFFECT_RUNTIME_INFO_SCHEMA_VERSION,
                "fingerprint": fingerprint,
                "pid": 99_999_999,
                "host": "127.0.0.1",
                "port": 9,
                "token": "stale-after-reboot",
            }
        ),
        encoding="utf-8",
    )

    replacement = effect_runtime.effect_runtime_result("runtime.ping", {})

    assert replacement["ready"] is True
    assert int(replacement["pid"]) != 99_999_999
    effect_runtime.effect_runtime_result("runtime.shutdown", {}, retry_safe=False)


def test_dead_startup_lock_is_reclaimed_without_waiting_for_age_timeout(
    tmp_path: Path,
    monkeypatch,
) -> None:
    runtime_dir = tmp_path / "runtime"
    monkeypatch.setattr(effect_runtime, "_runtime_dir", lambda: runtime_dir)
    monkeypatch.setenv("LOOPX_EFFECT_RUNTIME_IDLE_MS", "1000")
    runtime_dir.mkdir()
    fingerprint = effect_runtime._runtime_fingerprint()
    lock = runtime_dir / f"start-{fingerprint[:16]}.lock"
    lock.write_text("99999999\n", encoding="utf-8")

    started_at = time.monotonic()
    replacement = effect_runtime.effect_runtime_result("runtime.ping", {})

    assert replacement["ready"] is True
    assert time.monotonic() - started_at < 3
    effect_runtime.effect_runtime_result("runtime.shutdown", {}, retry_safe=False)


@pytest.mark.parametrize(
    ("replace_lock", "failure_at"),
    [
        pytest.param(False, "sync", id="owned-lock-sync"),
        pytest.param(True, "fdopen", id="replacement-lock-fdopen"),
    ],
)
def test_failed_startup_lock_publication_allows_recovery(
    tmp_path: Path,
    monkeypatch,
    replace_lock: bool,
    failure_at: str,
) -> None:
    runtime_dir = tmp_path / "runtime"
    monkeypatch.setattr(effect_runtime, "_runtime_dir", lambda: runtime_dir)
    fingerprint = effect_runtime._runtime_fingerprint()
    info_path = effect_runtime._runtime_info_path(fingerprint)
    lock = runtime_dir / f"start-{fingerprint[:16]}.lock"
    replacement = tmp_path / "replacement.lock"
    replacement_owner = f" {os.getpid()}\n"
    if replace_lock:
        replacement.write_text(replacement_owner, encoding="utf-8")
    stat_path = Path.stat
    fsync = os.fsync
    fdopen = os.fdopen
    failed_descriptor = None
    failure_errno = errno.ENOSPC if failure_at == "sync" else errno.EMFILE

    def fail_owned_lock(descriptor: int) -> None:
        nonlocal failed_descriptor
        try:
            lock_stat = stat_path(lock)
        except FileNotFoundError:
            return
        if os.path.samestat(os.fstat(descriptor), lock_stat):
            failed_descriptor = descriptor
            raise OSError(failure_errno, f"synthetic startup lock {failure_at} failure")

    def fail_lock_sync(descriptor: int) -> None:
        fail_owned_lock(descriptor)
        fsync(descriptor)

    def fail_lock_fdopen(descriptor: int, *args, **kwargs):
        fail_owned_lock(descriptor)
        return fdopen(descriptor, *args, **kwargs)

    def observe_path(path: Path, *args, **kwargs):
        if path == lock and failed_descriptor is not None and replacement.exists():
            replacement.replace(lock)
        return stat_path(path, *args, **kwargs)

    with monkeypatch.context() as failing_io:
        if failure_at == "sync":
            failing_io.setattr(os, "fsync", fail_lock_sync)
        else:
            failing_io.setattr(os, "fdopen", fail_lock_fdopen)
        failing_io.setattr(Path, "stat", observe_path)
        with pytest.raises(effect_runtime.EffectRuntimeStartupError) as failure:
            effect_runtime.effect_runtime_result("runtime.ping", {}, retry_safe=False)

    assert failure.value.diagnostic_code == "runtime_request_failed"
    assert isinstance(failure.value.__cause__, OSError)
    assert failure.value.__cause__.errno == failure_errno
    assert failed_descriptor is not None
    try:
        os.fstat(failed_descriptor)
    except OSError as closed:
        assert closed.errno == errno.EBADF
    else:
        os.close(failed_descriptor)
        pytest.fail("failed startup retained the raw lock descriptor")
    assert not info_path.exists()
    if replace_lock:
        assert lock.read_text(encoding="utf-8") == replacement_owner
        return

    assert not lock.exists()
    try:
        recovered = effect_runtime.effect_runtime_result("runtime.ping", {}, retry_safe=False)
        assert recovered["ready"] is True
    finally:
        if info_path.exists():
            effect_runtime.effect_runtime_result("runtime.shutdown", {}, retry_safe=False)
    assert not lock.exists()


def test_live_startup_lock_is_not_reclaimed_after_age_threshold(
    tmp_path: Path,
    monkeypatch,
) -> None:
    runtime_dir = tmp_path / "runtime"
    runtime_dir.mkdir()
    fingerprint = "f" * 64
    info_path = runtime_dir / "runtime.json"
    lock = runtime_dir / f"start-{fingerprint[:16]}.lock"
    lock.write_text(f"{os.getpid()}\n", encoding="utf-8")
    stale = time.time() - 11
    os.utime(lock, (stale, stale))
    clock = {"monotonic": 0.0}

    def unexpected_launch(*_args, **_kwargs):
        raise AssertionError("a live startup lock owner must not be replaced")

    def sleep(seconds: float) -> None:
        clock["monotonic"] += seconds

    monkeypatch.setattr(effect_runtime, "_node_executable", lambda: "node")
    monkeypatch.setattr(effect_runtime.subprocess, "Popen", unexpected_launch)
    monkeypatch.setattr(effect_runtime, "STARTUP_LOCK_TIMEOUT_SECONDS", 0.05)
    monkeypatch.setattr(effect_runtime, "STARTUP_POLL_SECONDS", 0.005)
    monkeypatch.setattr(
        effect_runtime,
        "time",
        SimpleNamespace(
            monotonic=lambda: clock["monotonic"],
            sleep=sleep,
            time=time.time,
        ),
    )

    with pytest.raises(
        effect_runtime.EffectRuntimeStartupError,
        match="startup lock timed out",
    ):
        effect_runtime._start_runtime(
            fingerprint=fingerprint,
            info_path=info_path,
        )

    assert lock.read_text(encoding="utf-8") == f"{os.getpid()}\n"


def test_runtime_ready_budget_starts_after_start_lock_acquisition(
    tmp_path: Path,
    monkeypatch,
) -> None:
    runtime_dir = tmp_path / "runtime"
    runtime_dir.mkdir()
    fingerprint = "f" * 64
    info_path = runtime_dir / "runtime.json"
    lock = runtime_dir / f"start-{fingerprint[:16]}.lock"
    lock.write_text(f"{os.getpid()}\n", encoding="utf-8")
    clock = {"monotonic": 0.0}
    ready_info = {
        "schema_version": effect_runtime.EFFECT_RUNTIME_INFO_SCHEMA_VERSION,
        "fingerprint": fingerprint,
        "pid": os.getpid(),
        "host": "127.0.0.1",
        "port": 1,
        "token": "fixture-token",
    }

    def sleep(seconds: float) -> None:
        clock["monotonic"] += seconds
        lock.unlink(missing_ok=True)

    def read_info(_path: Path, *, fingerprint: str):
        assert fingerprint == "f" * 64
        return ready_info if clock["monotonic"] >= 1.5 else None

    class _RunningProcess:
        def poll(self):
            return None

        def terminate(self) -> None:
            raise AssertionError("the runtime still has a fresh ready budget")

    monkeypatch.setattr(effect_runtime, "_read_info", read_info)
    monkeypatch.setattr(effect_runtime, "_node_executable", lambda: "node")
    monkeypatch.setattr(
        effect_runtime.subprocess,
        "Popen",
        lambda *_args, **_kwargs: _RunningProcess(),
    )
    monkeypatch.setattr(effect_runtime, "STARTUP_LOCK_TIMEOUT_SECONDS", 1.0)
    monkeypatch.setattr(effect_runtime, "STARTUP_READY_TIMEOUT_SECONDS", 1.0)
    monkeypatch.setattr(effect_runtime, "STARTUP_POLL_SECONDS", 0.75)
    monkeypatch.setattr(
        effect_runtime,
        "time",
        SimpleNamespace(
            monotonic=lambda: clock["monotonic"],
            sleep=sleep,
            time=time.time,
        ),
    )

    assert (
        effect_runtime._start_runtime(
            fingerprint=fingerprint,
            info_path=info_path,
        )
        == ready_info
    )
    assert clock["monotonic"] == 1.5


@pytest.mark.parametrize(
    ("failure", "simulate_permission_denied", "expected_code"),
    [
        # Exercise directory occupation and Windows open-directory permission error
        # through the production runtime request path. Live mutation-lock timeout
        # is covered by test_a_doomed_runtime_keeps_its_exact_code_after_the_ready_budget.
        (
            "directory",
            True,
            "io_permission_denied" if os.name == "nt" else "io_is_directory",
        ),
    ],
)
def test_locator_publication_failure_surfaces_safe_typed_startup_diagnostic(
    tmp_path: Path,
    monkeypatch,
    failure: str,
    simulate_permission_denied: bool,
    expected_code: str,
) -> None:
    marker = "private-locator-fixture"
    runtime_dir = tmp_path / marker
    runtime_dir.mkdir(mode=0o700)
    monkeypatch.setattr(effect_runtime, "_runtime_dir", lambda: runtime_dir)
    info_path = effect_runtime._runtime_info_path(effect_runtime._runtime_fingerprint())
    lock_path = Path(f"{info_path}.ts-effect.lock")
    lock_owner = {"pid": os.getpid(), "token": "private-lock-token-fixture"}
    if failure == "directory":
        info_path.mkdir()
    else:
        lock_path.write_text(json.dumps(lock_owner), encoding="utf-8")

    if simulate_permission_denied:
        original_read_text = Path.read_text

        def deny_directory_read(path: Path, *args, **kwargs):
            if path == info_path:
                raise PermissionError("synthetic denied directory open")
            return original_read_text(path, *args, **kwargs)

        monkeypatch.setattr(Path, "read_text", deny_directory_read)

    captures: list[bytes] = []
    read_stderr = effect_runtime._read_startup_stderr

    def capture(stream):
        raw = read_stderr(stream)
        captures.append(raw)
        return raw

    monkeypatch.setattr(effect_runtime, "_read_startup_stderr", capture)
    with pytest.raises(effect_runtime.EffectRuntimeStartupError) as raised:
        effect_runtime.effect_runtime_result("runtime.ping", {}, retry_safe=False)

    assert raised.value.diagnostic_code == expected_code
    assert "could not publish its startup locator" in str(raised.value)
    assert len(captures) == 1
    envelope = json.loads(captures[0])
    assert envelope == {
        "schema_version": effect_runtime.EFFECT_RUNTIME_STARTUP_ERROR_SCHEMA_VERSION,
        "code": expected_code,
        "message": str(raised.value),
    }
    assert marker not in captures[0].decode()
    assert lock_owner["token"] not in captures[0].decode()
    assert not list(runtime_dir.glob("start-*.lock"))
    if failure == "directory":
        assert info_path.is_dir(), "startup diagnostics must not repair a foreign locator"
    else:
        assert not info_path.exists(), "a failed publisher must not claim readiness"
        assert json.loads(lock_path.read_text()) == lock_owner


def test_a_doomed_runtime_keeps_its_exact_code_after_the_ready_budget(
    tmp_path: Path,
    monkeypatch,
) -> None:
    """A runtime that publishes after the ready budget keeps its exact code.

    The managed runtime publishes its typed startup diagnostic when it gives
    up, which for a live mutation lock happens after the TypeScript
    mutation-lock budget. A host that stops waiting at the ready budget
    discards that diagnostic and reports a generic timeout instead.
    """

    marker = "private-locator-fixture"
    runtime_dir = tmp_path / marker
    runtime_dir.mkdir(mode=0o700)
    monkeypatch.setattr(effect_runtime, "_runtime_dir", lambda: runtime_dir)
    info_path = effect_runtime._runtime_info_path(effect_runtime._runtime_fingerprint())
    lock_path = Path(f"{info_path}.ts-effect.lock")
    lock_owner = {"pid": os.getpid(), "token": "live-owner"}
    lock_path.write_text(json.dumps(lock_owner), encoding="utf-8")
    # The ready budget expires before the runtime has waited out the
    # TypeScript mutation-lock budget, which is the case this covers.
    monkeypatch.setattr(effect_runtime, "STARTUP_READY_TIMEOUT_SECONDS", 1.0)

    published: list[bytes] = []
    read_stderr = effect_runtime._read_startup_stderr

    def capture(stream):
        raw = read_stderr(stream)
        if raw:
            published.append(raw)
        return raw

    monkeypatch.setattr(effect_runtime, "_read_startup_stderr", capture)
    with pytest.raises(effect_runtime.EffectRuntimeStartupError) as raised:
        effect_runtime.effect_runtime_result("runtime.ping", {}, retry_safe=False)

    assert raised.value.diagnostic_code == "mutation_lock_timeout"
    assert "could not publish its startup locator" in str(raised.value)
    assert published, "the runtime must publish its diagnostic before it exits"
    envelopes = [
        json.loads(line)
        for line in published[-1].decode("utf-8").splitlines()
        if line.strip().startswith("{")
    ]
    assert envelopes[-1] == {
        "schema_version": effect_runtime.EFFECT_RUNTIME_STARTUP_ERROR_SCHEMA_VERSION,
        "code": "mutation_lock_timeout",
        "message": str(raised.value),
    }
    assert marker not in published[-1].decode()
    assert lock_owner["token"] not in published[-1].decode()
    assert not info_path.exists(), "a failed publisher must not claim readiness"
    assert json.loads(lock_path.read_text()) == lock_owner


def test_an_envelope_published_before_the_deadline_is_still_read(
    tmp_path: Path,
    monkeypatch,
) -> None:
    """A published envelope survives an exit that the parent's poll missed.

    The parent polls once more after the ready loop, but it uses that poll
    only to decide whether to terminate the child and never reads the capture
    again. An envelope the runtime had already published is therefore lost
    whenever the exit lands between the parent's last in-loop poll and the
    ready deadline.
    """

    runtime_dir = tmp_path / "runtime"
    runtime_dir.mkdir()
    fingerprint = "f" * 64
    info_path = runtime_dir / "runtime.json"
    clock = {"monotonic": 0.0}
    envelope = json.dumps({
        "schema_version": effect_runtime.EFFECT_RUNTIME_STARTUP_ERROR_SCHEMA_VERSION,
        "code": "mutation_lock_timeout",
        "message": "TypeScript Effect runtime could not publish its startup locator",
    }).encode("utf-8")

    class _ExitingProcess:
        def poll(self):
            # The exit lands after the parent's last in-loop poll.
            return 2 if clock["monotonic"] >= 1.0 else None

        def terminate(self) -> None:
            raise AssertionError("an exited child must not be terminated")

    def sleep(seconds: float) -> None:
        clock["monotonic"] += seconds

    monkeypatch.setattr(effect_runtime, "_read_info", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(effect_runtime, "_node_executable", lambda: "node")
    monkeypatch.setattr(
        effect_runtime.subprocess,
        "Popen",
        lambda *_args, **_kwargs: _ExitingProcess(),
    )
    monkeypatch.setattr(effect_runtime, "_read_startup_stderr", lambda _stream: envelope)
    monkeypatch.setattr(effect_runtime, "STARTUP_READY_TIMEOUT_SECONDS", 1.0)
    monkeypatch.setattr(effect_runtime, "STARTUP_POLL_SECONDS", 0.5)
    monkeypatch.setattr(
        effect_runtime,
        "time",
        SimpleNamespace(
            monotonic=lambda: clock["monotonic"],
            sleep=sleep,
            time=time.time,
        ),
    )

    with pytest.raises(effect_runtime.EffectRuntimeStartupError) as raised:
        effect_runtime._start_runtime(fingerprint=fingerprint, info_path=info_path)

    assert raised.value.diagnostic_code == "mutation_lock_timeout"


def test_a_runtime_that_never_publishes_still_reports_a_bounded_timeout(
    tmp_path: Path,
    monkeypatch,
) -> None:
    """The diagnostic grace window stays bounded and still times out.

    A runtime that publishes nothing must not hold its caller open: the host
    waits one bounded grace window, terminates the runtime and reports the
    generic timeout.
    """

    runtime_dir = tmp_path / "runtime"
    runtime_dir.mkdir()
    fingerprint = "f" * 64
    info_path = runtime_dir / "runtime.json"
    clock = {"monotonic": 0.0}
    terminated: list[bool] = []

    class _RunningProcess:
        def poll(self):
            return None

        def terminate(self) -> None:
            terminated.append(True)

    def sleep(seconds: float) -> None:
        clock["monotonic"] += seconds

    monkeypatch.setattr(effect_runtime, "_read_info", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(effect_runtime, "_node_executable", lambda: "node")
    monkeypatch.setattr(
        effect_runtime.subprocess,
        "Popen",
        lambda *_args, **_kwargs: _RunningProcess(),
    )
    monkeypatch.setattr(effect_runtime, "_read_startup_stderr", lambda _stream: b"")
    monkeypatch.setattr(effect_runtime, "STARTUP_READY_TIMEOUT_SECONDS", 1.0)
    monkeypatch.setattr(effect_runtime, "STARTUP_POLL_SECONDS", 0.5)
    monkeypatch.setattr(
        effect_runtime,
        "time",
        SimpleNamespace(
            monotonic=lambda: clock["monotonic"],
            sleep=sleep,
            time=time.time,
        ),
    )

    with pytest.raises(effect_runtime.EffectRuntimeStartupError) as raised:
        effect_runtime._start_runtime(fingerprint=fingerprint, info_path=info_path)

    assert raised.value.diagnostic_code == "runtime_startup_timeout"
    assert terminated, "a runtime that never publishes must be terminated"
    assert clock["monotonic"] == pytest.approx(
        effect_runtime.STARTUP_READY_TIMEOUT_SECONDS
        + effect_runtime.STARTUP_DIAGNOSTIC_GRACE_SECONDS
    )


def test_runtime_ping_survives_denied_post_publication_chmod(
    tmp_path: Path,
    monkeypatch,
    request: pytest.FixtureRequest,
) -> None:
    runtime_dir = tmp_path / "runtime"
    monkeypatch.setattr(effect_runtime, "_runtime_dir", lambda: runtime_dir)
    monkeypatch.setenv("LOOPX_EFFECT_RUNTIME_IDLE_MS", "60000")
    denied = tmp_path / "post-publication-chmod-denied"
    preload = tmp_path / "deny-locator-chmod.mjs"
    preload.write_text("""import fs from 'node:fs';
import {sep} from 'node:path';
import {syncBuiltinESMExports} from 'node:module';
const original = fs.promises.chmod;
fs.promises.chmod = async function(path, mode) {
  if (String(path).startsWith(process.env.LOOPX_TEST_RUNTIME_DIR + sep) &&
      String(path).endsWith('.json')) {
    fs.writeFileSync(process.env.LOOPX_TEST_CHMOD_DENIED, 'denied');
    const error = new Error('synthetic denied post-publication chmod');
    error.code = 'EACCES';
    throw error;
  }
  return original.call(this, path, mode);
};
syncBuiltinESMExports();
""", encoding="utf-8")
    monkeypatch.setenv("NODE_OPTIONS", f"--import={preload.as_uri()}")
    monkeypatch.setenv("LOOPX_TEST_RUNTIME_DIR", str(runtime_dir))
    monkeypatch.setenv("LOOPX_TEST_CHMOD_DENIED", str(denied))
    request.addfinalizer(effect_runtime.restart_effect_runtime)

    result = effect_runtime.effect_runtime_result(
        "runtime.ping", {}, retry_safe=False,
    )

    info_path = effect_runtime._runtime_info_path(effect_runtime._runtime_fingerprint())
    assert result["pid"] > 0
    assert json.loads(info_path.read_text(encoding="utf-8"))["pid"] == result["pid"]
    assert not denied.exists(), "the publisher should not chmod an already private locator"
    if os.name == "posix":
        assert info_path.stat().st_mode & 0o777 == 0o600


def test_early_runtime_exit_surfaces_stable_startup_diagnostic(
    tmp_path: Path,
    monkeypatch,
) -> None:
    runtime_dir = tmp_path / "runtime"
    monkeypatch.setattr(effect_runtime, "_runtime_dir", lambda: runtime_dir)
    monkeypatch.setattr(effect_runtime, "_node_executable", lambda: "node")

    class _ExitedProcess:
        def poll(self) -> int:
            return 23

    launch: dict[str, object] = {}

    def popen(*_args, **kwargs):
        launch.update(kwargs)
        return _ExitedProcess()

    monkeypatch.setattr(
        effect_runtime.subprocess,
        "Popen",
        popen,
    )

    try:
        effect_runtime.effect_runtime_result("runtime.ping", {})
    except effect_runtime.EffectRuntimeStartupError as exc:
        assert exc.diagnostic_code == "runtime_exited_before_ready"
        assert "exit_code=23" in str(exc)
    else:
        raise AssertionError("an early runtime exit must fail with a stable diagnostic")
    assert launch["close_fds"] is True


def test_request_startup_retry_boundary(
    tmp_path: Path,
    monkeypatch,
) -> None:
    runtime_dir = tmp_path / "runtime"
    monkeypatch.setattr(effect_runtime, "_runtime_dir", lambda: runtime_dir)
    ready_info = {
        "schema_version": effect_runtime.EFFECT_RUNTIME_INFO_SCHEMA_VERSION,
        "fingerprint": effect_runtime._runtime_fingerprint(),
        "pid": os.getpid(),
        "host": "127.0.0.1",
        "port": 1,
        "token": "fixture-token",
    }

    for retry_safe, successful_attempt, expected_attempts in (
        (False, None, 1),
        (True, None, 2),
        (True, 2, 2),
    ):
        attempts = {"count": 0}

        def start_runtime(*, fingerprint: str, info_path: Path, _attempts=attempts, _succ=successful_attempt):
            _attempts["count"] += 1
            assert fingerprint == ready_info["fingerprint"]
            assert info_path.parent == runtime_dir
            if _attempts["count"] == _succ:
                return ready_info
            raise effect_runtime.EffectRuntimeStartupError(
                "runtime exited before ready",
                diagnostic_code="runtime_exited_before_ready",
            )

        monkeypatch.setattr(effect_runtime, "_start_runtime", start_runtime)
        monkeypatch.setattr(
            effect_runtime,
            "_request_with_info",
            lambda info, **_kwargs: {"result": {"pid": info["pid"]}},
        )

        if successful_attempt is not None:
            assert effect_runtime.effect_runtime_result(
                "runtime.ping",
                {},
                retry_safe=retry_safe,
            ) == {"pid": os.getpid()}
        else:
            with pytest.raises(
                effect_runtime.EffectRuntimeStartupError,
                match="runtime exited before ready",
            ) as exc_info:
                effect_runtime.effect_runtime_result(
                    "turn_journal.write",
                    {},
                    retry_safe=retry_safe,
                )
            assert exc_info.value.diagnostic_code == "runtime_exited_before_ready"

        assert attempts["count"] == expected_attempts


def test_managed_runtime_releases_memory_after_idle_timeout(
    tmp_path: Path,
    monkeypatch,
) -> None:
    retirement_lock_delay = 0.6
    runtime_dir = tmp_path / "runtime"
    monkeypatch.setattr(effect_runtime, "_runtime_dir", lambda: runtime_dir)
    monkeypatch.setenv("LOOPX_EFFECT_RUNTIME_IDLE_MS", "150")
    # Keep the tested idle lifecycle independent of client source-scan cost.
    fingerprint = effect_runtime._runtime_fingerprint()
    monkeypatch.setattr(
        effect_runtime, "_runtime_fingerprint_for_request", lambda: fingerprint,
    )

    original = effect_runtime.effect_runtime_result("runtime.ping", {})
    original_pid = int(original["pid"])
    # Retirement acquires the shared locator lock, whose legal wait is 5 s.
    # The previous 2 s deadline was shorter than that contract. This bounds
    # eventual cleanup without changing the 150 ms server idle policy.
    deadline = time.monotonic() + 6
    if retirement_lock_delay:
        info_path = effect_runtime._runtime_info_path(fingerprint)
        lock_path = Path(f"{info_path}.ts-effect.lock")
        lock_path.write_text(json.dumps({"pid": os.getpid(), "token": "retirement-holder"}))
        try:
            time.sleep(retirement_lock_delay)
            assert info_path.exists(), "retirement must respect the locator writer fence"
            assert effect_runtime._pid_is_alive(original_pid)
        finally:
            lock_path.unlink(missing_ok=True)
    while list(runtime_dir.glob("runtime-*.json")) and time.monotonic() < deadline:
        time.sleep(0.025)

    assert list(runtime_dir.glob("runtime-*.json")) == []
    replacement = effect_runtime.effect_runtime_result("runtime.ping", {})
    assert int(replacement["pid"]) != original_pid

    _shut_down_runtime()


@pytest.mark.parametrize(
    ("shutdown", "disconnect", "cache_fault"),
    [
        pytest.param(False, False, "throws", id="idle-connected-failed-cache"),
        pytest.param(True, True, "blocked", id="shutdown-timed-out-blocked-cache"),
    ],
)
def test_runtime_drains_admitted_write_before_exit(
    tmp_path: Path, monkeypatch, request, capsys, shutdown: bool, disconnect: bool,
    cache_fault: str | None,
) -> None:
    """Socket lifetime must not define the lifetime of an accepted effect."""
    processes = []
    root, captures = observe_copied_runtime(tmp_path, monkeypatch, request, processes=processes)
    if cache_fault:
        # Exercise cache failure even under an outer coverage/disabled-cache run,
        # using only this fixture's private cache rather than an inherited one.
        monkeypatch.delenv("NODE_DISABLE_COMPILE_CACHE", raising=False)
        monkeypatch.delenv("NODE_COMPILE_CACHE", raising=False)
        monkeypatch.setenv("NODE_V8_COVERAGE", "")
        # Fault only the optional cache call in this disposable real server.
        # The accepted write, result transport and locator locks stay real.
        cache = root / "effect_runtime_compile_cache.ts"
        source = cache.read_text()
        assert source.count("flushCompileCache();") == 1
        fault = ('Atomics.wait(new Int32Array(new SharedArrayBuffer(4)), 0, 0, 60_000);'
                 if cache_fault == "blocked" else 'throw new Error("fixture cache failure");')
        cache.write_text(source.replace("flushCompileCache();", fault, 1))
    runtime_dir = tmp_path / "runtime"
    monkeypatch.setattr(effect_runtime, "_runtime_dir", lambda: runtime_dir)
    monkeypatch.setenv("LOOPX_EFFECT_RUNTIME_IDLE_MS", "250")
    journal_path = tmp_path / "admitted-turn.json"
    lock_path = Path(f"{journal_path}.ts-effect.lock")
    lock_path.write_text(json.dumps({"pid": os.getpid(), "token": "fixture-holder"}))
    effect_id = _effect_id("drain-before-exit")
    journal = _journal(effect_id)
    # This test covers draining an admitted effect, not cold source discovery.
    # Resolve the unchanged fixture revision before starting the 250 ms idle
    # window; otherwise client-side scans can retire the server before send.
    # Source freshness/replacement is exercised separately in this suite.
    fingerprint = effect_runtime._runtime_fingerprint()
    monkeypatch.setattr(
        effect_runtime, "_runtime_fingerprint_for_request", lambda: fingerprint,
    )
    original = effect_runtime.effect_runtime_result("runtime.ping", {})
    info_path = effect_runtime._runtime_info_path(fingerprint)
    info = json.loads(info_path.read_text(encoding="utf-8"))

    def write() -> dict[str, object]:
        return effect_runtime.effect_runtime_result(
            "turn_journal.write",
            {"path": str(journal_path), "journal": journal, "expected_effect_id": effect_id},
            timeout=0.1 if disconnect else 3,
            retry_safe=False,
        )

    try:
        with ThreadPoolExecutor(max_workers=1) as executor:
            pending = executor.submit(write)
            if disconnect:
                with pytest.raises(effect_runtime.EffectRuntimeResponseAmbiguous):
                    pending.result(timeout=2)
            else:
                time.sleep(0.1)
            rejected = _raw_runtime_response(info, (json.dumps({
                "schema_version": effect_runtime.EFFECT_RUNTIME_REQUEST_SCHEMA_VERSION,
                "token": "wrong-token", "request_id": "rejected", "method": "runtime.ping", "params": {},
            }) + "\n").encode())
            assert rejected["ok"] is False
            assert rejected["error"]["code"] == "authentication_failed"
            # A second, completed request must not mark the outstanding write idle.
            observed = effect_runtime._request_with_info(
                info, request_id="still-serving", method="runtime.ping", params={}, timeout=2,
            )
            assert observed["result"]["pid"] == original["pid"]
            if shutdown:
                effect_runtime._request_with_info(
                    info, request_id="drain-shutdown", method="runtime.shutdown", params={}, timeout=2,
                )
            time.sleep(0.6)  # More than two idle windows while the real lock is held.
            try:
                assert effect_runtime._pid_is_alive(original["pid"]), "accepted work was abandoned"
                assert info_path.exists(), "locator retired before the accepted effect settled"
                assert not journal_path.exists()
                if shutdown:
                    with pytest.raises(OSError):
                        socket.create_connection((str(info["host"]), int(info["port"])), timeout=0.2)
            finally:
                lock_path.unlink(missing_ok=True)
            if not disconnect:
                result = pending.result(timeout=3)
                assert result["appended"] is True and result["replayed"] is False
            # Allow the existing 5 s locator-lock budget, plus the idle window.
            deadline = time.monotonic() + 6
            while info_path.exists() and time.monotonic() < deadline:
                time.sleep(0.025)
            assert not info_path.exists(), "settled runtime must still retire when idle or stopped"
            while time.monotonic() < deadline:
                effect_runtime._reap_exited_runtime_child(info)
                if not effect_runtime._pid_is_alive(original["pid"]):
                    break
                time.sleep(0.025)
            assert not effect_runtime._pid_is_alive(original["pid"]), "retirement must release the runtime process"
            assert json.loads(journal_path.read_text(encoding="utf-8")) == journal
            if cache_fault:
                assert not any(path.is_file() for path in (runtime_dir / "compile-cache").rglob("*")), (
                    "failed optional persistence must not re-enter the main environment's native exit flush"
                )
            assert capsys.readouterr().out == "", "healthy drains must stay quiet"
    except Exception as error:
        try:
            print("runtime drain diagnostic: " + json.dumps({
                "shutdown": shutdown,
                "disconnected": disconnect,
                "permanent_io_error": isinstance(error, effect_runtime.EffectRuntimePermanentIOError),
                "runtime": file_state(info_path, int(original["pid"])),
                "journal": file_state(journal_path, int(original["pid"])),
                "events": failure_trace(captures),
                "trace_limit": "first 16 KiB / last 64 events; shared-offset reads may race writes",
            }))
        except Exception:
            pass  # Preserve the original failure even when observation fails.
        raise
    finally:
        lock_path.unlink(missing_ok=True)
        reap_copied_runtime(processes, int(original["pid"]))


def test_runtime_drain_io_failure_reports_cause_without_suppressing_error(
    tmp_path: Path, monkeypatch, request, capsys, diagnostics_available: bool = True,
) -> None:
    """A real directory substitution must fail the original accepted-write test."""
    journal = tmp_path / "admitted-turn.json"
    lock = Path(f"{journal}.ts-effect.lock")
    unlink = Path.unlink
    injected = False

    def substitute_directory(path, *args, **kwargs):
        nonlocal injected
        if path == lock and not injected:
            injected = True
            journal.mkdir()
        return unlink(path, *args, **kwargs)

    monkeypatch.setattr(Path, "unlink", substitute_directory)
    if not diagnostics_available:
        def failed_observation(_):
            raise OSError("synthetic unavailable observation")
        monkeypatch.setitem(globals(), "failure_trace", failed_observation)
    with pytest.raises(effect_runtime.EffectRuntimePermanentIOError):
        test_runtime_drains_admitted_write_before_exit(
            tmp_path, monkeypatch, request, capsys, shutdown=True, disconnect=False,
            cache_fault=None,
        )
    output = capsys.readouterr().out
    prefix = "runtime drain diagnostic: "
    reports = [json.loads(line[len(prefix):]) for line in output.splitlines() if line.startswith(prefix)]
    assert len(reports) == (1 if diagnostics_available else 0)
    if diagnostics_available:
        assert reports[0]["permanent_io_error"] is True
        errors = [row for row in reports[0]["events"] if row["event"] == "request_error"]
        assert any(row.get("code") == "EISDIR" and row.get("syscall") in {"read", "open"}
                   and type(row.get("errno")) is int for row in errors)
    assert journal.is_dir(), "diagnostics cannot pretend the write committed"
    assert str(tmp_path) not in output and "fixture-holder" not in output


def _envelope(code: str, received: str) -> bytes:
    """Frame one startup rejection the way the managed server publishes it.

    ``ensure_ascii=False`` mirrors ``JSON.stringify``, which leaves U+0085 and
    the two separators raw while escaping everything below U+0020.
    """

    return (
        json.dumps(
            {
                "schema_version": (
                    effect_runtime.EFFECT_RUNTIME_STARTUP_ERROR_SCHEMA_VERSION
                ),
                "code": code,
                "message": 'idle timeout guidance (received "' + received + '")',
            },
            ensure_ascii=False,
        )
        + "\n"
    ).encode("utf-8")


def test_startup_diagnostic_survives_a_padding_value_it_quotes_back() -> None:
    """One envelope is one record, whatever the rejected value contains."""
    for received, label in (
        ("\u0085150\u0085", "NEL"),
        ("\u2028150\u2028", "LINE SEPARATOR"),
        ("\u2029150\u2029", "PARAGRAPH SEPARATOR"),
        ("\u001c150\u001c", "FILE SEPARATOR"),
        (" 150 ", "ASCII space"),
    ):
        envelope = _envelope("invalid_idle_timeout", received)

        recovered = effect_runtime._startup_diagnostic(envelope)

        assert recovered is not None, label
        code, message = recovered
        assert code == "invalid_idle_timeout"
        assert "150" in message


def test_startup_diagnostic_recovers_the_envelope_beside_other_output() -> None:
    """Framing is per record, so earlier noise does not bury the diagnostic."""

    envelope = _envelope("invalid_idle_timeout", " 150 ").decode("utf-8")
    stderr = (
        "npm warn ignoring empty lockfile\n"
        "node:events:496\n" + envelope + "Warning: fsync() failed\n"
    ).encode("utf-8")

    recovered = effect_runtime._startup_diagnostic(stderr)

    assert recovered is not None
    assert recovered[0] == "invalid_idle_timeout"


def test_startup_diagnostic_ignores_stderr_without_an_envelope() -> None:
    """A crash trace is not a typed configuration diagnostic."""

    stderr = (
        "node:internal/process/promises:391\n"
        "    triggerUncaughtException(err, true);\n"
        "    ^\n"
        "Error: listen EACCES\n"
    ).encode("utf-8")

    assert effect_runtime._startup_diagnostic(stderr) is None


@pytest.mark.parametrize(
    "raw_idle_ms",
    [
        "",
        # Echoed back by the runtime without escaping, and honoured as a
        # newline by str.splitlines(): the two together used to mask the
        # typed diagnostic behind runtime_exited_before_ready.
        "\u2028150\u2028",
    ],
)
def test_invalid_idle_timeout_configuration_fails_closed(
    tmp_path: Path,
    monkeypatch,
    raw_idle_ms: str,
) -> None:
    runtime_dir = tmp_path / "runtime"
    monkeypatch.setattr(effect_runtime, "_runtime_dir", lambda: runtime_dir)
    monkeypatch.setenv("LOOPX_EFFECT_RUNTIME_IDLE_MS", raw_idle_ms)

    with pytest.raises(
        effect_runtime.EffectRuntimeStartupError,
        match="LOOPX_EFFECT_RUNTIME_IDLE_MS",
    ) as exc_info:
        effect_runtime.effect_runtime_result("runtime.ping", {})

    assert exc_info.value.diagnostic_code == "invalid_idle_timeout"
    assert list(runtime_dir.glob("runtime-*.json")) == []


def test_valid_idle_timeout_configuration_serves_requests(
    tmp_path: Path,
    monkeypatch,
) -> None:
    raw_idle_ms: str | None = "2147483647"
    runtime_dir = tmp_path / "runtime"
    monkeypatch.setattr(effect_runtime, "_runtime_dir", lambda: runtime_dir)
    if raw_idle_ms is None:
        monkeypatch.delenv("LOOPX_EFFECT_RUNTIME_IDLE_MS", raising=False)
    else:
        monkeypatch.setenv("LOOPX_EFFECT_RUNTIME_IDLE_MS", raw_idle_ms)

    try:
        result = effect_runtime.effect_runtime_result("runtime.ping", {})
        assert int(result["pid"]) > 0
    finally:
        try:
            _shut_down_runtime()
        except Exception:
            pass


def test_rpc_json_preserves_legacy_values_with_valid_utf8() -> None:
    for text in (
        "quotes: \"\\\n\r\t\x00; Unicode: 中文🙂\u2028\u2029",
        "lone: \ud800; low: \udfff; paired: \ud83d\ude42; backslash: \\ud800",
    ):
        value = {"text": text, "nested": [None, True, 0, -1, 1.25]}
        encoded = effect_runtime._encode_rpc_json(value)
        assert json.loads(encoded.decode("utf-8")) == json.loads(json.dumps(value))
        assert b"\n" not in encoded, "newlines inside values must not end the frame"
        if "中文" in text:
            assert "中文🙂".encode() in encoded
        else:
            assert b"\\ud800" in encoded and b"\\udfff" in encoded

    ascii_value = {"text": "quote: \"; slash: \\; line: \n", "count": 17}
    assert effect_runtime._encode_rpc_json(ascii_value) == json.dumps(
        ascii_value, separators=(",", ":"),
    ).encode("ascii")


@pytest.mark.parametrize(
    ("transport", "repeats", "snapshot", "automatic"),
    [
        pytest.param("tcp", 380_000, False, False, id="tcp-inline"),
        pytest.param("tcp", 900_000, True, True, id="tcp-projection-snapshot"),
        pytest.param("stdio" if os.name == "posix" else "tcp", 380_000, False, True, id="projection-inline"),
        pytest.param(
            "stdio" if os.name == "posix" else "tcp",
            900_000,
            True,
            False,
            id="stdio-snapshot",
        ),
    ],
)
def test_complete_unicode_context_uses_actual_wire_bytes_and_snapshot_fallback(
    tmp_path: Path, monkeypatch, repeats: int, snapshot: bool, transport: str, automatic: bool,
) -> None:
    monkeypatch.setattr(effect_runtime, "_runtime_dir", lambda: tmp_path / "runtime")
    monkeypatch.setenv("LOOPX_EFFECT_RUNTIME_TRANSPORT", transport)
    # The smaller source fits 8 MiB in UTF-8 but exceeds it when ASCII-escaped.
    text = "保留🙂" * repeats + "\nFinal constraint: retain the original Goal."
    params = {
        "required_reads": [{"source": "goal_state", "command": "read synthetic goal"}],
        "source_results": [{"command": "read synthetic goal", "content": {
            "text": text, "full_source": True, "state_file": "synthetic-goal.md",
            "revision": "sha256:" + hashlib.sha256(text.encode()).hexdigest(),
        }}],
        "require_full_goal_source": True,
    }
    assert len(json.dumps(params).encode()) > 8 * 1024 * 1024
    captured: list[dict[str, object]] = []
    delivered_snapshots: list[str] = []
    temporary_paths: list[Path] = []

    def observe_request(data):
        request = json.loads(data)
        if request["method"] == "work_item.context.project":
            captured.append(request)
            assert len(data) <= 8 * 1024 * 1024
            if "params_ref" in request:
                ref = request["params_ref"]
                path = Path(ref["path"])
                body = path.read_bytes()
                assert ref["byte_count"] == len(body)
                assert ref["sha256"] == hashlib.sha256(body).hexdigest()
                assert "保留🙂".encode() in body and json.loads(body) == params
                temporary_paths.extend([path, Path(request["response_sink"])])
            else:
                assert "保留🙂".encode() in data and request["params"] == params
    original_send = socket.socket.sendall
    original_exchange = effect_runtime.EffectRuntimeStdio.exchange
    original_read_snapshot = effect_runtime._read_local_snapshot_response

    def observe_send(connection, data, flags=0):
        observe_request(data)
        return original_send(connection, data, flags)

    def observe_exchange(pipe, data, timeout, limit):
        observe_request(data)
        return original_exchange(pipe, data, timeout, limit)

    def observe_read_snapshot(envelope, sink, **kwargs):
        result = original_read_snapshot(envelope, sink, **kwargs)
        delivered_snapshots.append(kwargs["request_id"])
        return result

    original_encode = effect_runtime._encode_rpc_json
    payload_encodes = 0
    text_bytes = len(text.encode())

    def count_payload(value):
        nonlocal payload_encodes
        data = original_encode(value)
        if len(data) >= text_bytes:
            payload_encodes += 1
        return data

    monkeypatch.setattr(effect_runtime, "_encode_rpc_json", count_payload)
    monkeypatch.setattr(socket.socket, "sendall", observe_send)
    monkeypatch.setattr(effect_runtime.EffectRuntimeStdio, "exchange", observe_exchange)
    monkeypatch.setattr(effect_runtime, "_read_local_snapshot_response", observe_read_snapshot)
    try:
        if automatic:
            result = effect_runtime.effect_runtime_projection_result("work_item.context.project", params)
        else:
            result = effect_runtime.effect_runtime_result("work_item.context.project", params, large_local_snapshot=snapshot)
        assert payload_encodes == 1
        assert result["required_reads"] == []
        assert result["work_context"]["sources"][0]["content"]["text"] == text
        assert len(captured) == 1
        assert ("params_ref" in captured[0]) is snapshot
        assert delivered_snapshots == ([captured[0]["request_id"]] if snapshot else [])
        assert all(not path.exists() for path in temporary_paths)
        assert effect_runtime.effect_runtime_result("runtime.ping", {})["pid"] > 0
    finally:
        effect_runtime.effect_runtime_result("runtime.shutdown", {}, retry_safe=False)


@pytest.mark.skipif(os.name != "posix", reason="POSIX pipes")
def test_stdio_runtime_is_process_owned_and_never_uses_tcp(
    tmp_path: Path, monkeypatch,
) -> None:
    monkeypatch.setattr(effect_runtime, "_runtime_dir", lambda: tmp_path / "runtime")
    monkeypatch.delenv("LOOPX_EFFECT_RUNTIME_TRANSPORT", raising=False)
    tcp = effect_runtime.effect_runtime_result("runtime.ping", {})
    try:
        with monkeypatch.context() as pipe_env:
            pipe_env.setenv("LOOPX_EFFECT_RUNTIME_TRANSPORT", "stdio")

            def refuse_tcp(*args, **kwargs):
                pytest.fail("stdio tried to discover or connect to the TCP daemon")

            pipe_env.setattr(socket, "create_connection", refuse_tcp)
            pipe_env.setattr(effect_runtime, "_inspect_runtime_locator", refuse_tcp)
            assert effect_runtime.restart_effect_runtime()["status"] == "not_running"
            shallow = effect_runtime.collect_effect_runtime_readiness()
            assert shallow["runtime_lifecycle"]["state"] == "stopped"
            try:
                ping = effect_runtime.effect_runtime_result("runtime.ping", {})
                assert ping["pid"] != tcp["pid"]
                ids = {
                    "goal_id": "pipe-fixture", "agent_id": "pipe-agent",
                    "todo_id": "pipe-todo",
                }

                def effect_id(index: int) -> str:
                    result = effect_runtime.effect_runtime_result(
                        "settlement.identity", {**ids, "turn_instance_id": str(index)},
                    )
                    return result["effect_id"]

                with ThreadPoolExecutor(max_workers=4) as pool:
                    assert list(pool.map(effect_id, range(8))) == [
                        f"pipe-fixture:pipe-agent:pipe-todo:{index}" for index in range(8)
                    ]
                deep = effect_runtime.collect_effect_runtime_readiness(deep=True)
                assert deep["semantic_probe"] == "passed"
                assert deep["runtime_lifecycle"]["transport"] == "stdio"
                assert deep["runtime_lifecycle"]["locator_state"] == "missing"
                assert deep["runtime_identity"] == effect_runtime.runtime_identity_from_info(ping)
                assert effect_runtime.effect_runtime_result("runtime.ping", {}) == ping
            finally:
                assert effect_runtime.restart_effect_runtime(wait_for_exit=True)["status"] == "stopped"

        assert effect_runtime.effect_runtime_result("runtime.ping", {}) == tcp
    finally:
        effect_runtime.restart_effect_runtime(wait_for_exit=True)


def test_fragmented_utf8_request_dispatches_only_the_first_complete_frame(
    _shared_effect_runtime,
) -> None:
    _runtime_dir, ping, info = _shared_effect_runtime
    first = json.dumps({
        "schema_version": effect_runtime.EFFECT_RUNTIME_REQUEST_SCHEMA_VERSION,
        "token": info["token"], "request_id": "fragmented", "method": "runtime.ping",
        "params": {"text": "界🙂\nmore"},
    }, ensure_ascii=False).encode()
    second = json.dumps({
        "schema_version": effect_runtime.EFFECT_RUNTIME_REQUEST_SCHEMA_VERSION,
        "token": info["token"], "request_id": "ignored", "method": "runtime.shutdown",
        "params": {},
    }).encode() + b"\n"
    split = first.index("界".encode())
    with socket.create_connection((info["host"], info["port"]), timeout=2) as connection:
        connection.settimeout(.02)
        # Split inside a UTF-8 code point and withhold the physical newline.
        for piece in [first[:split + 1], first[split + 1:split + 2], first[split + 2:]]:
            connection.sendall(piece)
            with pytest.raises(socket.timeout):
                connection.recv(1)
        connection.sendall(b"\n" + second)
        connection.settimeout(2)
        response = b""
        while b"\n" not in response:
            chunk = connection.recv(64 * 1024)
            assert chunk
            response += chunk
    answer = json.loads(response)
    assert answer["ok"] is True and answer["request_id"] == "fragmented"
    assert answer["result"]["pid"] == ping["pid"]
    assert effect_runtime.effect_runtime_result("runtime.ping", {})["pid"] == ping["pid"]


def test_oversized_request_is_rejected_before_runtime_dispatch(
    _shared_effect_runtime,
) -> None:
    _runtime_dir, original, _info = _shared_effect_runtime
    original_pid = int(original["pid"])
    oversized = "x" * (effect_runtime.MAX_REQUEST_BYTES + 1)

    try:
        effect_runtime.effect_runtime_result(
            "effect.interpret_turn_result",
            {"packet": {"oversized": oversized}, "identity": {}},
        )
    except effect_runtime.EffectRuntimeRejected as exc:
        assert "request is oversized" in str(exc)
    else:
        raise AssertionError("oversized request must fail before dispatch")

    assert (
        effect_runtime.effect_runtime_result("runtime.ping", {})["pid"] == original_pid
    )


def test_large_local_response_digest_failure_is_ambiguous(tmp_path: Path) -> None:
    sink = tmp_path / "response.json"
    sink.write_text('{"untrusted":"response"}', encoding="utf-8")
    envelope = {
        "schema_version": effect_runtime.EFFECT_RUNTIME_RESPONSE_SCHEMA_VERSION,
        "request_id": "request-1", "ok": True,
        "result_ref": {"byte_count": sink.stat().st_size, "sha256": "0" * 64},
    }
    with pytest.raises(effect_runtime.EffectRuntimeResponseAmbiguous) as error:
        effect_runtime._read_local_snapshot_response(
            envelope, sink, method="goal.checkpoint_read_context.commit",
            request_id="request-1", timeout=10,
        )
    assert error.value.diagnostic_code == "runtime_response_ambiguous"


def test_controller_snapshot_retains_private_file_and_method_guards(
    tmp_path: Path, _shared_effect_runtime,
) -> None:
    import tempfile

    from tests.test_loop_turn_loop_controller import _envelope

    _runtime_dir, _ping, info = _shared_effect_runtime
    with tempfile.TemporaryDirectory(prefix="loopx-effect-", dir=tmp_path) as directory:
        root = Path(directory)
        private_permissions.protect_private_path(root, directory=True)
        params = root / "params.json"
        sink = root / "response.json"
        decision = _envelope(should_run=True)
        decision["work_context"] = {"text": "G" * 2_420_000}
        params.touch()
        sink.touch()
        private_permissions.protect_private_path(params)
        private_permissions.protect_private_path(sink)
        params.write_text(json.dumps({"operation": "disposition", "decision": decision, "receipt": None}))
        ref = {"schema_version": "loopx_effect_runtime_snapshot_v0", "path": str(params),
               "byte_count": params.stat().st_size, "sha256": hashlib.sha256(params.read_bytes()).hexdigest()}

        def request(reference, method="turn.controller"):
            return _raw_runtime_response(info, (json.dumps({
                "schema_version": effect_runtime.EFFECT_RUNTIME_REQUEST_SCHEMA_VERSION,
                "token": info["token"], "request_id": "controller-snapshot", "method": method,
                "params_ref": reference, "response_sink": str(sink),
            }) + "\n").encode())

        result = request(ref)
        assert result["ok"] is True and result["result"]["value"]["disposition"] == "run_now"
        for bad_ref in ({**ref, "sha256": "0" * 64}, {**ref, "byte_count": ref["byte_count"] - 1},
                        {**ref, "byte_count": effect_runtime.MAX_LOCAL_SNAPSHOT_BYTES + 1},
                        {**ref, "schema_version": "unsupported"}):
            rejected = request(bad_ref)
            assert rejected["ok"] is False and rejected["error"]["kind"] == "request_rejected"
        rejected = request(ref, method="runtime.ping")
        assert rejected["ok"] is False and "snapshot transport is unavailable" in rejected["error"]["message"]
        if os.name != "nt":
            params.chmod(0o644)
            assert request(ref)["ok"] is False
            params.chmod(0o600)
            link = root / "link.json"
            link.symlink_to(params)
            assert request({**ref, "path": str(link)})["ok"] is False
        assert request(ref)["ok"] is True
    assert not root.exists()


def test_raw_socket_wire_boundaries_and_corrupt_journal(
    tmp_path: Path,
    _shared_effect_runtime,
) -> None:
    _runtime_dir, ping, info = _shared_effect_runtime

    # 1. Oversized multibyte raw socket frame returns typed request_too_large.
    unit = "界".encode()
    repeats = effect_runtime.MAX_REQUEST_BYTES // len(unit) + 1
    oversized = _raw_runtime_response(info, unit * repeats)
    assert oversized == {
        "schema_version": effect_runtime.EFFECT_RUNTIME_RESPONSE_SCHEMA_VERSION,
        "request_id": "unknown",
        "ok": False,
        "error": {
            "kind": "request_rejected",
            "code": "request_too_large",
            "message": "Effect runtime request exceeds the 8 MiB limit",
        },
    }

    # 2. Exact inclusive 8 MiB frame (including trailing whitespace and LF) succeeds.
    envelope = json.dumps({
        "schema_version": effect_runtime.EFFECT_RUNTIME_REQUEST_SCHEMA_VERSION,
        "token": info["token"], "request_id": "at-limit", "method": "runtime.ping",
        "params": {},
    }).encode()
    payload = envelope + b" " * (8 * 1024 * 1024 - len(envelope) - 1) + b"\n"
    answer = _raw_runtime_response(info, payload)
    assert answer["ok"] is True and answer["request_id"] == "at-limit"
    assert answer["result"]["pid"] == ping["pid"]

    # 3. Non-object JSON frame is rejected at the socket boundary.
    non_obj = _raw_runtime_response(info, b"null\n")
    assert non_obj["request_id"] == "unknown"
    assert non_obj["ok"] is False
    assert non_obj["error"] == {
        "kind": "request_rejected",
        "code": "invalid_request",
        "message": "Effect runtime request must be an object",
    }

    # 4. Corrupt persisted journal maps to bounded internal failure without path leak.
    journal_path = tmp_path / "corrupt-turn-journal.json"
    journal_path.write_text("{not-json", encoding="utf-8")
    with pytest.raises(effect_runtime.EffectRuntimeInternalError) as caught:
        effect_runtime.effect_runtime_result(
            "turn_journal.write",
            {
                "path": str(journal_path),
                "journal": _journal(_effect_id("effect-one")),
                "expected_effect_id": _effect_id("effect-one"),
            },
        )
    assert caught.value.diagnostic_code == "unexpected_handler_error"
    assert str(caught.value) == "Effect runtime handler failed unexpectedly"
    assert str(journal_path) not in str(caught.value)
    assert effect_runtime.effect_runtime_result("runtime.ping", {})["pid"] == ping["pid"]


def test_remote_error_envelope_preserves_typed_exception() -> None:
    cases = [
        (
            {"kind": "request_rejected", "code": "invalid_request", "message": "bad"},
            effect_runtime.EffectRuntimeRejected,
            None,
        ),
        (
            {"kind": "conflict", "code": "state_conflict", "message": "stale"},
            effect_runtime.EffectRuntimeConflict,
            None,
        ),
        (
            {"kind": "io_transient", "code": "io_busy", "message": "busy"},
            effect_runtime.EffectRuntimeTransientIOError,
            True,
        ),
        (
            {"kind": "io_permanent", "code": "io_not_found", "message": "gone"},
            effect_runtime.EffectRuntimePermanentIOError,
            False,
        ),
        (
            {
                "kind": "lock_timeout",
                "code": "mutation_lock_timeout",
                "message": "waited",
            },
            effect_runtime.EffectRuntimeLockTimeout,
            None,
        ),
        (
            {
                "kind": "internal_failure",
                "code": "unexpected_handler_error",
                "message": "failed",
            },
            effect_runtime.EffectRuntimeInternalError,
            None,
        ),
    ]
    for payload, exception_type, transient in cases:
        error = effect_runtime._remote_runtime_error(payload)

        assert isinstance(error, exception_type)
        assert error.error_kind == payload["kind"]
        assert error.diagnostic_code == payload["code"]
        if transient is not None:
            assert isinstance(error, effect_runtime.EffectRuntimeIOError)
            assert error.transient is transient


def test_invalid_remote_error_envelope_fails_as_bounded_internal_error() -> None:
    error = effect_runtime._remote_runtime_error(
        {"kind": "internal_failure", "message": "/private/path\nstack"}
    )

    assert isinstance(error, effect_runtime.EffectRuntimeInternalError)
    assert error.diagnostic_code == "invalid_error_envelope"
    assert "/private/path" not in str(error)


def test_remote_request_details_preserve_first_message_and_reject_malformed_transport() -> None:
    payload = {"kind": "request_rejected", "code": "invalid_request", "message": "first failure",
               "details": ["second failure", "third failure"]}
    error = effect_runtime._remote_runtime_error(payload)
    assert isinstance(error, effect_runtime.EffectRuntimeRejected)
    assert str(error) == "first failure"
    assert error.details == ("second failure", "third failure")
    for malformed in (None, "detail", [1], ["x" * 241], ["x"] * 129):
        error = effect_runtime._remote_runtime_error(payload | {"details": malformed})
        assert isinstance(error, effect_runtime.EffectRuntimeInternalError)
        assert error.diagnostic_code == "invalid_error_envelope"
