"""Tests for Effect Runtime keep-alive TCP pooling and top-level entrypoint scoping."""

from __future__ import annotations

import argparse
import os
import signal
import socket
import subprocess
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

import loopx.cli as cli_module
import loopx.cli_runtime as cli_runtime_module
import loopx.status_server as status_server_module
from loopx.control_plane import effect_runtime
from loopx.control_plane.runtime import child_reaper, tcp_pool


@pytest.mark.parametrize("idle_ms", [None, "0" * 5000 + "120000"], ids=["default", "padded-decimal"])
def test_keepalive_pool_reuses_single_tcp_connection_and_cleans_up_on_shutdown(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    idle_ms: str | None,
) -> None:
    monkeypatch.setattr(effect_runtime, "_runtime_dir", lambda: tmp_path)
    monkeypatch.delenv("LOOPX_EFFECT_RUNTIME_TRANSPORT", raising=False)
    if idle_ms is None:
        monkeypatch.delenv("LOOPX_EFFECT_RUNTIME_IDLE_MS", raising=False)
    else:
        monkeypatch.setenv("LOOPX_EFFECT_RUNTIME_IDLE_MS", idle_ms)

    created_sockets: list[socket.socket] = []
    real_create_connection = tcp_pool._DEFAULT_CREATE_CONNECTION

    def counting_connect(*args: object, **kwargs: object) -> socket.socket:
        sock = real_create_connection(*args, **kwargs)  # type: ignore[arg-type]
        created_sockets.append(sock)
        return sock

    # Patch both socket.create_connection and tcp_pool's sentinel so
    # tcp_keepalive_eligible stays True while counting actual TCP dials.
    monkeypatch.setattr(tcp_pool, "_DEFAULT_CREATE_CONNECTION", counting_connect)
    monkeypatch.setattr(socket, "create_connection", counting_connect)

    try:
        with effect_runtime.effect_runtime_request_scope():
            for _ in range(10):
                result = effect_runtime.effect_runtime_result("runtime.ping", {})
                assert isinstance(result, dict) and result.get("fingerprint")
        # 10 consecutive RPCs should dial exactly one persistent TCP connection.
        assert len(created_sockets) == 1
    finally:
        effect_runtime.restart_effect_runtime(timeout=5.0, wait_for_exit=True)
        tcp_pool.close_all_pooled_connections()


def test_short_idle_timeout_disables_tcp_keepalive_pooling(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("LOOPX_EFFECT_RUNTIME_IDLE_MS", "500")
    assert tcp_pool.tcp_keepalive_eligible(
        method="runtime.ping",
        connect_fn=tcp_pool._DEFAULT_CREATE_CONNECTION,
    ) is False
    monkeypatch.setenv("LOOPX_EFFECT_RUNTIME_IDLE_MS", "10000")
    assert tcp_pool.tcp_keepalive_eligible(
        method="runtime.ping",
        connect_fn=tcp_pool._DEFAULT_CREATE_CONNECTION,
    ) is True
    assert tcp_pool.tcp_keepalive_eligible(
        method="runtime.shutdown",
        connect_fn=tcp_pool._DEFAULT_CREATE_CONNECTION,
    ) is False


@pytest.mark.parametrize(("raw", "expected_age"), [
    pytest.param(None, 30.0, id="default"),
    pytest.param("1999", 0.0, id="short-timeout"),
    pytest.param("0" * 5000 + "2000", 0.5, id="zero-padded-threshold"),
    pytest.param("2147483647", 30.0, id="max-server-timeout"),
    pytest.param("2147483648", 0.0, id="outside-server-range"),
    pytest.param("9" * 400, 0.0, id="above-float-range"),
    pytest.param("２０００", 0.0, id="non-ascii-decimal"),
    pytest.param("²", 0.0, id="non-decimal-digit"),
])
def test_client_pool_bounds_follow_server_idle_timer(
    monkeypatch: pytest.MonkeyPatch, raw: str | None, expected_age: float,
) -> None:
    if raw is None:
        monkeypatch.delenv("LOOPX_EFFECT_RUNTIME_IDLE_MS", raising=False)
    else:
        monkeypatch.setenv("LOOPX_EFFECT_RUNTIME_IDLE_MS", raw)
    assert tcp_pool._max_idle_age_seconds() == expected_age


def test_request_scope_memoizes_runtime_info_and_invalidates_on_shutdown(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(effect_runtime, "_runtime_dir", lambda: tmp_path)
    monkeypatch.delenv("LOOPX_EFFECT_RUNTIME_TRANSPORT", raising=False)

    read_calls = 0
    original_read_info = effect_runtime._read_info

    def counting_read_info(path: Path, *, fingerprint: str) -> object:
        nonlocal read_calls
        read_calls += 1
        return original_read_info(path, fingerprint=fingerprint)

    monkeypatch.setattr(effect_runtime, "_read_info", counting_read_info)

    try:
        # Warm up daemon first outside the counted window.
        effect_runtime.effect_runtime_result("runtime.ping", {})
        read_calls = 0
        with effect_runtime.effect_runtime_request_scope():
            for _ in range(8):
                result = effect_runtime.effect_runtime_result("runtime.ping", {})
                assert isinstance(result, dict) and result.get("fingerprint")
            assert read_calls == 1
            # Shutdown inside the scope must invalidate memoized locator info.
            effect_runtime.effect_runtime_result("runtime.shutdown", {}, retry_safe=False)
            scope = effect_runtime._REQUEST_RUNTIME_REVISION.get()
            assert scope is not None
            assert scope._runtime_info == {}
    finally:
        effect_runtime.restart_effect_runtime(timeout=5.0, wait_for_exit=True)
        tcp_pool.close_all_pooled_connections()


def test_non_retryable_request_refreshes_cached_endpoint_after_idle_exit(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(effect_runtime, "_runtime_dir", lambda: tmp_path)
    monkeypatch.setenv("LOOPX_EFFECT_RUNTIME_IDLE_MS", "100")
    monkeypatch.delenv("LOOPX_EFFECT_RUNTIME_TRANSPORT", raising=False)
    try:
        with effect_runtime.effect_runtime_request_scope():
            first = effect_runtime.effect_runtime_result("runtime.ping", {})
            deadline = time.monotonic() + 5
            while time.monotonic() < deadline:
                effect_runtime._reap_exited_runtime_child(first)
                if not effect_runtime._pid_is_alive(first["pid"]):
                    break
                time.sleep(0.02)
            assert not effect_runtime._pid_is_alive(first["pid"])
            if os.name != "nt":
                assert first["pid"] not in child_reaper._spawned_runtime_children
                with pytest.raises(ChildProcessError):
                    os.waitpid(first["pid"], os.WNOHANG)
            second = effect_runtime.effect_runtime_result("runtime.ping", {}, retry_safe=False)
            assert second["ready"] is True
            assert second["pid"] != first["pid"]
    finally:
        effect_runtime.restart_effect_runtime(timeout=5.0, wait_for_exit=True)
        tcp_pool.close_all_pooled_connections()


@pytest.mark.skipif(os.name == "nt", reason="POSIX child reaping isolation")
def test_pid_is_alive_does_not_reap_unrelated_child_processes() -> None:
    child = subprocess.Popen(
        [sys.executable, "-c", "import sys; sys.stdout.write('done'); sys.stdout.flush(); sys.exit(7)"],
        stdout=subprocess.PIPE,
    )
    try:
        assert child.stdout is not None
        assert child.stdout.read() == b"done"
        # Wait briefly so the child enters zombie state before probing.
        time.sleep(0.05)
        effect_runtime._pid_is_alive(child.pid)
        assert child.wait(timeout=5) == 7
    finally:
        if child.poll() is None:
            child.terminate()
            child.wait(timeout=5)


@pytest.mark.skipif(os.name == "nt", reason="POSIX PID-reuse child reaping isolation")
@pytest.mark.parametrize("trigger", ["liveness_probe", "next_daemon_sweep"])
def test_reused_pid_after_old_daemon_reap_preserves_unrelated_child_exit_code(
    trigger: str,
) -> None:
    # Simulate an earlier tracked daemon that was already reaped via its own
    # Popen handle, after which the OS reassigned the same PID to a different
    # child process in this Python process.
    old_daemon = subprocess.Popen([sys.executable, "-c", "pass"])
    assert old_daemon.wait(timeout=5) == 0

    unrelated = subprocess.Popen(
        [sys.executable, "-c", "import sys; sys.stdout.write('done'); sys.stdout.flush(); sys.exit(7)"],
        stdout=subprocess.PIPE,
    )
    replacement: subprocess.Popen[bytes] | None = None
    try:
        assert unrelated.stdout is not None
        assert unrelated.stdout.read() == b"done"
        time.sleep(0.05)
        with child_reaper._spawned_runtime_children_lock:
            child_reaper._spawned_runtime_children[unrelated.pid] = old_daemon
        if trigger == "liveness_probe":
            effect_runtime._pid_is_alive(unrelated.pid)
        else:
            replacement = subprocess.Popen(
                [sys.executable, "-c", "import sys; sys.stdin.read()"],
                stdin=subprocess.PIPE,
            )
            child_reaper.track_spawned_runtime_pid(replacement)
        with child_reaper._spawned_runtime_children_lock:
            assert unrelated.pid not in child_reaper._spawned_runtime_children
        assert unrelated.wait(timeout=5) == 7
    finally:
        with child_reaper._spawned_runtime_children_lock:
            child_reaper._spawned_runtime_children.pop(unrelated.pid, None)
            if replacement is not None:
                child_reaper._spawned_runtime_children.pop(replacement.pid, None)
        if unrelated.poll() is None:
            unrelated.terminate()
            unrelated.wait(timeout=5)
        if replacement is not None:
            if replacement.stdin is not None:
                replacement.stdin.close()
            if replacement.poll() is None:
                replacement.terminate()
            replacement.wait(timeout=5)


@pytest.mark.parametrize("retry_safe", [False, True])
def test_cached_endpoint_never_replays_after_send(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    retry_safe: bool,
) -> None:
    monkeypatch.setattr(effect_runtime, "_runtime_dir", lambda: tmp_path)
    monkeypatch.delenv("LOOPX_EFFECT_RUNTIME_IDLE_MS", raising=False)
    monkeypatch.delenv("LOOPX_EFFECT_RUNTIME_TRANSPORT", raising=False)
    sent = 0
    sendall = socket.socket.sendall

    def fail_after_send(connection: socket.socket, data: bytes, flags: int = 0) -> None:
        nonlocal sent
        sent += 1
        sendall(connection, data, flags)
        raise BrokenPipeError("connection failed after dispatch")

    try:
        with effect_runtime.effect_runtime_request_scope():
            effect_runtime.effect_runtime_result("runtime.ping", {})
            with monkeypatch.context() as patch:
                patch.setattr(socket.socket, "sendall", fail_after_send)
                with pytest.raises(effect_runtime.EffectRuntimeResponseAmbiguous):
                    effect_runtime.effect_runtime_result("runtime.ping", {}, retry_safe=retry_safe)
            assert sent == 1
    finally:
        effect_runtime.restart_effect_runtime(timeout=5.0, wait_for_exit=True)
        tcp_pool.close_all_pooled_connections()


@pytest.mark.skipif(not hasattr(os, "fork"), reason="POSIX fork isolation")
def test_forked_client_discards_parent_sockets_and_lock(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(effect_runtime, "_runtime_dir", lambda: tmp_path)
    monkeypatch.delenv("LOOPX_EFFECT_RUNTIME_IDLE_MS", raising=False)
    monkeypatch.delenv("LOOPX_EFFECT_RUNTIME_TRANSPORT", raising=False)
    try:
        first = effect_runtime.effect_runtime_result("runtime.ping", {})
        assert tcp_pool._idle_sockets
        assert first["pid"] in child_reaper._spawned_runtime_children
        # A parent thread can own the pool and tracked-child locks when another thread forks.
        parent_lock = tcp_pool._pool_lock
        pid_lock = child_reaper._spawned_runtime_children_lock
        parent_lock.acquire()
        pid_lock.acquire()
        child_pid = -1
        try:
            child_pid = os.fork()
            if child_pid == 0:
                signal.alarm(3)
                try:
                    inherited = bool(tcp_pool._idle_sockets) or bool(child_reaper._spawned_runtime_children)
                    result = effect_runtime.effect_runtime_result("runtime.ping", {})
                    os._exit(0 if not inherited and result["pid"] == first["pid"] else 1)
                except BaseException:
                    os._exit(2)
        finally:
            if child_pid != 0:
                pid_lock.release()
                parent_lock.release()
        _, status = os.waitpid(child_pid, 0)
        assert os.waitstatus_to_exitcode(status) == 0, "child inherited a live socket, tracked pid, or locked pool"
        assert effect_runtime.effect_runtime_result("runtime.ping", {})["pid"] == first["pid"]
    finally:
        effect_runtime.restart_effect_runtime(timeout=5.0, wait_for_exit=True)
        tcp_pool.close_all_pooled_connections()


def test_full_cli_scopes_short_lived_commands_but_not_long_running_servers(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fingerprints: list[str] = []

    def next_fp() -> str:
        val = f"rev-{len(fingerprints) + 1}"
        fingerprints.append(val)
        return val

    monkeypatch.setattr(effect_runtime, "_runtime_fingerprint", next_fp)
    monkeypatch.setattr(cli_module, "build_parser", lambda: SimpleNamespace())

    observed_short: list[str] = []
    observed_long: list[str] = []

    def fake_dispatch(args: object, _raw_argv: list[str]) -> int:
        bucket = observed_long if getattr(args, "command", None) == "serve-status" else observed_short
        bucket.append(effect_runtime._runtime_fingerprint_for_request())
        bucket.append(effect_runtime._runtime_fingerprint_for_request())
        return 0

    monkeypatch.setattr(cli_module, "_dispatch_parsed_cli", fake_dispatch)

    monkeypatch.setattr(cli_module, "parse_cli_args", lambda _p, _a: SimpleNamespace(command="pr-review"))
    assert cli_module._main(["pr-review"]) == 0
    assert observed_short == ["rev-1", "rev-1"]

    monkeypatch.setattr(cli_module, "parse_cli_args", lambda _p, _a: SimpleNamespace(command="serve-status"))
    assert cli_module._main(["serve-status"]) == 0
    assert observed_long == ["rev-2", "rev-3"]


def test_selected_cli_dispatch_scopes_short_lived_commands(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fingerprints: list[str] = []

    def next_fp() -> str:
        val = f"rev-{len(fingerprints) + 1}"
        fingerprints.append(val)
        return val

    monkeypatch.setattr(effect_runtime, "_runtime_fingerprint", next_fp)
    observed: list[str] = []

    def fake_body(_args: object, _raw_argv: list[str]) -> int:
        observed.append(effect_runtime._runtime_fingerprint_for_request())
        observed.append(effect_runtime._runtime_fingerprint_for_request())
        return 0

    monkeypatch.setattr(cli_runtime_module, "_dispatch_selected_body", fake_body)
    assert cli_runtime_module._dispatch_selected(
        argparse.Namespace(command="heartbeat-prequota"), ["heartbeat-prequota"],
    ) == 0
    assert observed == ["rev-1", "rev-1"]
    assert fingerprints == ["rev-1"]


def test_status_server_http_methods_pin_one_request_scope(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fingerprints: list[str] = []

    def next_fp() -> str:
        val = f"rev-{len(fingerprints) + 1}"
        fingerprints.append(val)
        return val

    monkeypatch.setattr(effect_runtime, "_runtime_fingerprint", next_fp)
    handler = status_server_module.StatusRequestHandler.__new__(status_server_module.StatusRequestHandler)
    handler.path = "/ssh-hosts"
    seen: list[str] = []

    def fake_ssh_hosts() -> None:
        seen.append(effect_runtime._runtime_fingerprint_for_request())
        seen.append(effect_runtime._runtime_fingerprint_for_request())

    handler._handle_ssh_hosts = fake_ssh_hosts  # type: ignore[method-assign]
    handler.do_GET()
    assert seen == ["rev-1", "rev-1"]
    handler.do_GET()
    assert seen == ["rev-1", "rev-1", "rev-2", "rev-2"]
