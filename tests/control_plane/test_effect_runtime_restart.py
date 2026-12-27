"""A reused managed runtime keeps its own Node; operators need a restart path."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import json
import os
import socket
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace
import time

import pytest

from loopx.cli import build_parser
from loopx.cli_commands import doctor as doctor_command
from loopx.cli_commands.doctor import handle_doctor_command
from loopx.control_plane import effect_runtime
from loopx.doctor import render_doctor_markdown


def _runtime_info_path() -> Path:
    return effect_runtime._runtime_info_path(effect_runtime._runtime_fingerprint())


def _isolate_runtime(tmp_path: Path, monkeypatch) -> Path:
    runtime_dir = tmp_path / "runtime"
    monkeypatch.setattr(effect_runtime, "_runtime_dir", lambda: runtime_dir)
    monkeypatch.setenv("LOOPX_EFFECT_RUNTIME_IDLE_MS", "60000")
    return runtime_dir


def test_restart_reports_not_running_without_a_serving_runtime(
    tmp_path: Path,
    monkeypatch,
) -> None:
    _isolate_runtime(tmp_path, monkeypatch)
    result = effect_runtime.restart_effect_runtime()
    assert result["schema_version"] == "loopx_effect_runtime_restart_v0"
    assert result["status"] == "not_running"
    assert result["stopped"] is False
    assert result["previous_runtime_identity"] is None


@pytest.mark.parametrize(
    ("observed_token", "expected_status"),
    [("replacement", "stopped"), ("serving", "shutdown_pending")],
)
def test_ambiguous_shutdown_still_observes_the_serving_runtime(
    tmp_path: Path,
    monkeypatch,
    observed_token: str,
    expected_status: str,
) -> None:
    """A lost shutdown response is not proof of failure or permission to retry."""

    info = {"pid": 12345, "token": "serving"}
    monkeypatch.setattr(effect_runtime, "_runtime_fingerprint", lambda: "fixture")
    monkeypatch.setattr(
        effect_runtime, "_runtime_info_path", lambda _: tmp_path / "runtime.json"
    )
    monkeypatch.setattr(effect_runtime, "_read_info", lambda *_args, **_kwargs: info)
    requests = []

    def lost_shutdown_response(*_args, **kwargs):
        requests.append(kwargs["method"])
        raise effect_runtime.EffectRuntimeResponseAmbiguous(
            "runtime.shutdown", timeout=0.01
        )

    monkeypatch.setattr(
        effect_runtime,
        "_request_with_info",
        lost_shutdown_response,
    )
    monkeypatch.setattr(
        effect_runtime, "_serving_token", lambda _: (True, observed_token)
    )
    monkeypatch.setattr(effect_runtime, "_pid_is_alive", lambda _: True)

    result = effect_runtime.restart_effect_runtime(timeout=0.01)
    assert result["status"] == expected_status
    assert result["stopped"] is (expected_status == "stopped")
    assert requests == ["runtime.shutdown"]

    if observed_token == "replacement":
        monkeypatch.setattr(doctor_command, "collect_doctor", lambda **_: {"ok": True})
        captured: dict[str, object] = {}
        args = SimpleNamespace(
            deep=False,
            agent_type=None,
            installation_only=True,
            restart_runtime=True,
            subcommand_format="json",
            format="json",
        )
        assert handle_doctor_command(
            args, lambda payload, _format, _render: captured.update(payload)
        ) == 0
        assert captured["effect_runtime_restart"]["status"] == "stopped"
        assert requests == ["runtime.shutdown", "runtime.shutdown"]


@pytest.mark.parametrize("lost_response", ["eof", "timeout"])
def test_restart_observes_real_shutdown_transport_loss_without_retry(
    tmp_path: Path,
    monkeypatch,
    lost_response: str,
) -> None:
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        listener.listen()
        info = {
            "host": "127.0.0.1",
            "port": listener.getsockname()[1],
            "pid": os.getpid(),
            "token": "serving",
        }
        monkeypatch.setattr(effect_runtime, "_runtime_fingerprint", lambda: "fixture")
        monkeypatch.setattr(
            effect_runtime, "_runtime_info_path", lambda _: tmp_path / "runtime.json"
        )
        monkeypatch.setattr(effect_runtime, "_read_info", lambda *_a, **_k: info)
        monkeypatch.setattr(
            effect_runtime, "_serving_token", lambda _: (True, "replacement")
        )

        def serve_one() -> str:
            with listener.accept()[0] as connection:
                request = b""
                while b"\n" not in request:
                    request += connection.recv(4096)
                if lost_response == "timeout":
                    time.sleep(0.1)
                return json.loads(request)["method"]

        with ThreadPoolExecutor(max_workers=1) as executor:
            received = executor.submit(serve_one)
            result = effect_runtime.restart_effect_runtime(timeout=0.02)
            assert received.result(timeout=2) == "runtime.shutdown"
        assert result["status"] == "stopped"
        assert result["stopped"] is True


def test_restart_stops_the_runtime_that_carries_the_serving_identity(
    tmp_path: Path,
    monkeypatch,
) -> None:
    _isolate_runtime(tmp_path, monkeypatch)
    started = effect_runtime.effect_runtime_result("runtime.ping", {})
    readiness = effect_runtime.collect_effect_runtime_readiness()
    assert readiness["runtime_lifecycle"]["state"] == "running"
    identity = readiness["runtime_identity"]
    assert isinstance(identity, dict), readiness
    assert identity["schema_version"] == "loopx_sqlite_runtime_identity_v0"
    assert identity["node_version"]
    assert isinstance(identity["sqlite_authority_qualified"], bool)

    restarted = effect_runtime.restart_effect_runtime()
    assert restarted["status"] == "stopped", restarted
    assert restarted["stopped"] is True
    assert restarted["previous_runtime_identity"] == identity

    stopped = effect_runtime.collect_effect_runtime_readiness()
    assert stopped["runtime_lifecycle"]["state"] == "stopped"
    assert stopped["runtime_identity"] is None
    assert effect_runtime.restart_effect_runtime()["status"] == "not_running"
    replacement = effect_runtime.effect_runtime_result("runtime.ping", {})
    assert int(replacement["pid"]) != int(started["pid"])
    effect_runtime.effect_runtime_result("runtime.shutdown", {}, retry_safe=False)


def test_idle_runtime_retires_despite_a_silent_connection(
    tmp_path: Path,
    monkeypatch,
) -> None:
    _isolate_runtime(tmp_path, monkeypatch)
    monkeypatch.setenv("LOOPX_EFFECT_RUNTIME_IDLE_MS", "1500")
    started = effect_runtime.effect_runtime_result("runtime.ping", {})
    info = json.loads(_runtime_info_path().read_text(encoding="utf-8"))
    try:
        # A caller that connected and then died never sends a request or closes.
        with socket.create_connection((info["host"], int(info["port"]))):
            deadline = time.monotonic() + 20
            while True:
                # A POSIX child stays visible to the probe until its parent reaps it.
                effect_runtime._reap_exited_runtime_child(info)
                if not effect_runtime._pid_is_alive(int(started["pid"])):
                    break
                assert time.monotonic() < deadline, "idle runtime stayed alive without listening"
                time.sleep(0.2)
            assert not _runtime_info_path().exists()
            replacement = effect_runtime.effect_runtime_result("runtime.ping", {})
        assert int(replacement["pid"]) != int(started["pid"])
    finally:
        effect_runtime.effect_runtime_result("runtime.shutdown", {}, retry_safe=False)


def test_unqualified_serving_runtime_is_reported_with_a_restart_action(
    tmp_path: Path,
    monkeypatch,
) -> None:
    """The defect: the serving runtime keeps its own Node, so PATH alone cannot fix it."""

    _isolate_runtime(tmp_path, monkeypatch)
    effect_runtime.effect_runtime_result("runtime.ping", {})
    info_path = _runtime_info_path()
    info = json.loads(info_path.read_text(encoding="utf-8"))
    fresh_identity = info["runtime_identity"]
    info["runtime_identity"] = {
        "schema_version": "loopx_sqlite_runtime_identity_v0",
        "node_version": "v25.5.0",
        "sqlite_available": True,
        "sqlite_version": "3.51.2",
        "sqlite_source_id": "2025-08-01",
        "synchronous_statement_finalization": True,
        "sqlite_authority_qualified": False,
        "unavailable_reason": None,
    }
    info_path.write_text(json.dumps(info), encoding="utf-8")

    readiness = effect_runtime.collect_effect_runtime_readiness()
    assert readiness["ready"] is True
    assert readiness["runtime_lifecycle"]["state"] == "running"
    assert readiness["runtime_identity"]["node_version"] == "v25.5.0"
    assert readiness["runtime_identity"]["sqlite_authority_qualified"] is False
    action = readiness["recommended_action"]
    assert "loopx doctor --restart-runtime" in action, action
    rendered = render_doctor_markdown({"ok": True, "typescript_control_plane": readiness})
    assert "runtime_identity" in rendered
    assert "v25.5.0" in rendered and "3.51.2" in rendered

    assert effect_runtime.restart_effect_runtime()["status"] == "stopped"
    effect_runtime.effect_runtime_result("runtime.ping", {})
    restarted = effect_runtime.collect_effect_runtime_readiness()
    # The replacement runtime re-probes the Node it was started from, so a
    # restart is what makes an installed qualified Node take effect.
    assert restarted["runtime_identity"] == fresh_identity
    effect_runtime.effect_runtime_result("runtime.shutdown", {}, retry_safe=False)


def test_unqualified_sqlite_backup_returns_a_public_diagnostic_over_socket(
    tmp_path: Path,
    monkeypatch,
) -> None:
    _isolate_runtime(tmp_path, monkeypatch)
    monkeypatch.setenv("LOOPX_EFFECT_RUNTIME_TRANSPORT", "tcp")
    flags = os.environ.get("NODE_OPTIONS", "")
    monkeypatch.setenv("NODE_OPTIONS", f"{flags} --no-experimental-sqlite".strip())
    source, destination = tmp_path / "source.sqlite", tmp_path / "destination.sqlite"
    try:
        with pytest.raises(effect_runtime.EffectRuntimeRejected) as rejected:
            effect_runtime.effect_runtime_result(
                "coordination.sqlite_backup.snapshot",
                {"source_path": str(source), "destination_path": str(destination)},
            )
        error = rejected.value
        assert error.diagnostic_code == "sqlite_runtime_unqualified"
        assert "Node 24.21.0 or newer" in str(error)
        assert "loopx doctor --restart-runtime" in str(error)
        assert str(tmp_path) not in str(error)
        assert not destination.exists()
        assert effect_runtime.effect_runtime_result("runtime.ping", {})["pid"] > 0
    finally:
        effect_runtime.restart_effect_runtime()


def test_deep_readiness_reports_the_identity_of_the_runtime_it_started(
    tmp_path: Path,
    monkeypatch,
) -> None:
    """Reading identity before the probe would hide the pair serving later requests."""

    _isolate_runtime(tmp_path, monkeypatch)
    readiness = effect_runtime.collect_effect_runtime_readiness(deep=True)
    assert readiness["semantic_probe"] == "passed", readiness
    identity = readiness["runtime_identity"]
    assert isinstance(identity, dict), readiness
    path_node_version = subprocess.run(
        ["node", "--version"],
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()
    assert identity["node_version"] == path_node_version
    assert identity["sqlite_available"] is True
    effect_runtime.effect_runtime_result("runtime.shutdown", {}, retry_safe=False)


def test_doctor_registers_the_restart_flag_and_reports_its_result(
    tmp_path: Path,
    monkeypatch,
) -> None:
    args = build_parser().parse_args(["doctor", "--restart-runtime"])
    assert args.restart_runtime is True
    assert build_parser().parse_args(["doctor"]).restart_runtime is False

    _isolate_runtime(tmp_path, monkeypatch)
    effect_runtime.effect_runtime_result("runtime.ping", {})
    captured: dict[str, object] = {}
    args = SimpleNamespace(
        deep=False,
        agent_type=None,
        installation_only=True,
        restart_runtime=True,
        subcommand_format="json",
        format="json",
    )
    exit_code = handle_doctor_command(
        args,
        lambda payload, _format, _render: captured.update(payload),
    )
    assert exit_code in {0, 1}
    restart = captured.get("effect_runtime_restart")
    assert isinstance(restart, dict), captured
    assert restart["status"] == "stopped", restart
    rendered = render_doctor_markdown({**captured, "ok": True})
    assert "## Effect Runtime Restart" in rendered
    assert "- status: `stopped`" in rendered
    assert "stopped_runtime: Node" in rendered


@pytest.mark.parametrize(
    ("published", "token", "lock_state", "pid_alive", "expected"),
    [
        (False, None, "present", True, "shutdown_pending"),
        (False, None, "claim", True, "shutdown_pending"),
        (False, None, "released", True, "shutdown_pending"),
        (False, None, "unrelated", True, "stopped"),
        (False, None, "missing", True, "stopped"),
        (False, None, "denied", True, "shutdown_pending"),
        (True, None, "missing", True, "shutdown_pending"),
        (True, "replacement", "present", True, "stopped"),
        (True, "serving", "missing", True, "shutdown_pending"),
        (False, None, "present", False, "stopped"),
    ],
)
def test_restart_requires_observed_locator_retirement(
    tmp_path: Path, monkeypatch, published: bool, token: str | None,
    lock_state: str, pid_alive: bool, expected: str,
) -> None:
    """Missing/unknown locators cannot bypass pending or unreadable retirement."""
    info_path = tmp_path / "runtime.json"
    lock_path = info_path.with_name(info_path.name + ".ts-effect.lock")
    if lock_state in {"present", "claim", "released", "unrelated"}:
        suffix = {"present": "", "claim": ".claim.owned", "released": ".released.owned", "unrelated": ".unrelated"}[lock_state]
        lock_path = lock_path.with_name(lock_path.name + suffix)
        lock_path.write_text("owned retirement")
    original_iterdir = Path.iterdir

    def observe(path):
        if path == info_path.parent and lock_state == "denied":
            raise PermissionError("synthetic lock denial")
        return original_iterdir(path)

    monkeypatch.setattr(Path, "iterdir", observe)
    monkeypatch.setattr(effect_runtime, "_runtime_fingerprint", lambda: "fixture")
    monkeypatch.setattr(effect_runtime, "_runtime_info_path", lambda _: info_path)
    monkeypatch.setattr(effect_runtime, "_read_info", lambda *_a, **_kw:
                        {"pid": 12345, "token": "serving"})
    monkeypatch.setattr(effect_runtime, "_request_with_info", lambda *_a, **_kw: {})
    monkeypatch.setattr(effect_runtime, "_serving_token", lambda _: (published, token))
    monkeypatch.setattr(effect_runtime, "_pid_is_alive", lambda _: pid_alive)
    result = effect_runtime.restart_effect_runtime(timeout=0.01)
    assert result["status"] == expected
    assert result["stopped"] is (expected == "stopped")
    if lock_state in {"present", "claim", "released", "unrelated"}:
        assert lock_path.read_text() == "owned retirement", "readback must not erase locks"


@pytest.mark.parametrize("content", ["[]", "{}", '{"token": 7}', "not json"])
def test_unknown_locator_content_cannot_prove_a_stopped_runtime(
    tmp_path: Path, content: str,
) -> None:
    locator = tmp_path / "runtime.json"
    locator.write_text(content)
    assert effect_runtime._serving_token(locator) == (True, None)
    locator.unlink()
    assert effect_runtime._serving_token(locator) == (False, None)


@pytest.mark.skipif(os.name != "posix", reason="POSIX runtime session observation")
@pytest.mark.parametrize("observation_error", [TimeoutError, RuntimeError, PermissionError])
def test_namespace_restart_cannot_certify_failed_exit_observation(tmp_path, monkeypatch, observation_error):
    from loopx.extensions import process_runtime

    info = {"pid": 12345, "token": "serving"}
    monkeypatch.setattr(effect_runtime, "_runtime_fingerprint", lambda: "fixture")
    monkeypatch.setattr(effect_runtime, "_runtime_info_path", lambda _: tmp_path / "runtime.json")
    monkeypatch.setattr(effect_runtime, "_read_info", lambda *_a, **_kw: info)
    monkeypatch.setattr(effect_runtime, "_request_with_info", lambda *_a, **_kw: {})
    monkeypatch.setattr(effect_runtime, "_serving_token", lambda _: (True, "replacement"))
    monkeypatch.setattr(effect_runtime, "_pid_is_alive", lambda _: True)

    def unavailable(pid, timeout):
        assert pid == info["pid"]
        raise observation_error("synthetic unavailable exit observation")

    monkeypatch.setattr(process_runtime, "_posix_owned_group_has_exited", unavailable)
    result = effect_runtime.restart_effect_runtime(wait_for_exit=True)
    assert result["status"] == "shutdown_pending"
    assert result["stopped"] is False
    # Ordinary serving retirement retains its existing, non-destructive contract.
    assert effect_runtime.restart_effect_runtime()["status"] == "stopped"


@pytest.mark.skipif(os.name != "posix", reason="POSIX child reaping")
def test_namespace_shutdown_reaps_exited_child_before_disposal(tmp_path, monkeypatch):
    child = subprocess.Popen(
        [sys.executable, "-c", "import sys; sys.stdin.read()"],
        stdin=subprocess.PIPE, start_new_session=True,
    )
    info = {"pid": child.pid, "token": "serving"}
    requests = []

    def shutdown(_info, **kwargs):
        requests.append(kwargs["method"])
        assert effect_runtime._pid_is_alive(child.pid)
        # Signal real exit without polling or reaping in the fixture. The
        # shutdown caller must observe exit and reap this child itself.
        child.stdin.close()
        return {}

    monkeypatch.setattr(effect_runtime, "_request_with_info", shutdown)
    try:
        result = effect_runtime._stop_effect_runtime(
            tmp_path / "runtime.json", info, timeout=5, wait_for_process_exit=True,
        )
        assert result["stopped"] and result["status"] == "stopped"
        assert requests == ["runtime.shutdown"]
        assert not effect_runtime._pid_is_alive(child.pid), "Exited child must be reaped before cleanup returns"
        with pytest.raises(ChildProcessError):
            os.waitpid(child.pid, os.WNOHANG)
    finally:
        child.stdin.close()
        child.wait(timeout=5)


@pytest.mark.parametrize("transport", ["tcp", "stdio"])
@pytest.mark.parametrize("selection", ["missing", "unsupported"])
def test_failed_next_node_probe_keeps_serving_identity_without_restarting(
    tmp_path: Path, monkeypatch, transport: str, selection: str,
) -> None:
    """An unavailable next launcher must not hide the still-serving Node/SQLite pair."""
    if os.name != "posix":
        pytest.skip("POSIX launcher and stdio fixture")
    selected = effect_runtime._node_executable()
    _isolate_runtime(tmp_path, monkeypatch)
    monkeypatch.setenv("LOOPX_EFFECT_RUNTIME_TRANSPORT", transport)
    monkeypatch.setenv("LOOPX_NODE_BIN", selected)
    original = effect_runtime.effect_runtime_result("runtime.ping", {})
    identity_source = (json.loads(_runtime_info_path().read_text())
                       if transport == "tcp" else original)
    identity = effect_runtime.runtime_identity_from_info(identity_source)
    assert identity is not None
    bad = tmp_path / "private-unavailable-node"
    if selection == "unsupported":
        bad.write_text("#!/bin/sh\necho v22.22.3\n", encoding="utf-8")
        bad.chmod(0o755)
    monkeypatch.setenv("LOOPX_NODE_BIN", str(bad))
    try:
        with monkeypatch.context() as blocked:
            # Readiness may inspect the existing owner but cannot start, stop,
            # or dispatch semantic work when its local launcher probe failed.
            blocked.setattr(effect_runtime, "effect_runtime_result", lambda *_a, **_kw: pytest.fail("no semantic dispatch"))
            blocked.setattr(effect_runtime, "_start_runtime", lambda **_kw: pytest.fail("no replacement runtime"))
            blocked.setattr(effect_runtime, "_start_stdio_runtime", lambda *_a: pytest.fail("no replacement pipe"))
            for deep in (False, True):
                result = effect_runtime.collect_effect_runtime_readiness(deep=deep)
                assert result["ready"] is False
                assert result["status"] == selection
                assert result["semantic_probe"] == ("not_run" if deep else "not_requested")
                assert result["runtime_lifecycle"]["diagnostic_code"] == "node_unavailable"
                assert result["runtime_identity"] == identity
                assert str(bad) not in json.dumps(result)
                assert "LOOPX_NODE_BIN" in result["recommended_action"]
                assert ("next invocation" if transport == "stdio" else "loopx doctor --restart-runtime") in result["recommended_action"]
                rendered = render_doctor_markdown({"ok": False, "typescript_control_plane": result})
                assert identity["node_version"] in rendered
                assert identity["sqlite_version"] in rendered
        # Preserve the existing lifecycle: ordinary reuse keeps the same PID;
        # only an explicit restart ends it. No selected binary is auto-adopted.
        assert effect_runtime.effect_runtime_result("runtime.ping", {})["pid"] == original["pid"]
        assert effect_runtime.restart_effect_runtime(wait_for_exit=True)["status"] == "stopped"
        absent = effect_runtime.collect_effect_runtime_readiness(deep=True)
        assert absent["runtime_identity"] is None
        assert absent["ready"] is False
        assert "already running" not in absent["recommended_action"]
        monkeypatch.setenv("LOOPX_NODE_BIN", selected)
        replacement = effect_runtime.effect_runtime_result("runtime.ping", {})
        assert replacement["pid"] != original["pid"]
        assert effect_runtime.collect_effect_runtime_readiness(deep=True)["ready"] is True
    finally:
        effect_runtime.restart_effect_runtime(wait_for_exit=True)


@pytest.mark.parametrize("transport", ["tcp", "stdio"])
def test_valid_next_node_selection_keeps_serving_identity_until_restart(
    tmp_path: Path, monkeypatch, transport: str,
) -> None:
    """Probing a valid replacement must not relabel or restart the serving runtime."""
    if os.name != "posix":
        pytest.skip("POSIX launcher and stdio fixture")
    selected = effect_runtime._node_executable()
    _isolate_runtime(tmp_path, monkeypatch)
    monkeypatch.setenv("LOOPX_EFFECT_RUNTIME_TRANSPORT", transport)
    monkeypatch.setenv("LOOPX_NODE_BIN", selected)
    original = effect_runtime.effect_runtime_result("runtime.ping", {})
    identity_source = (json.loads(_runtime_info_path().read_text())
                       if transport == "tcp" else original)
    identity = effect_runtime.runtime_identity_from_info(identity_source)
    assert identity is not None
    replacement = tmp_path / "private-valid-node"
    replacement.write_text("#!/bin/sh\necho v24.99.0\n", encoding="utf-8")
    replacement.chmod(0o755)
    monkeypatch.setenv("LOOPX_NODE_BIN", str(replacement))
    try:
        for deep in (False, True):
            result = effect_runtime.collect_effect_runtime_readiness(deep=deep)
            assert result["ready"] is True
            assert result["detected_node_version"] == "24.99.0"
            assert result["runtime_identity"] == identity
            assert result["runtime_lifecycle"]["state"] == "running"
            rendered = render_doctor_markdown({"ok": True, "typescript_control_plane": result})
            assert identity["node_version"] in rendered
            assert identity["sqlite_version"] in rendered
        assert effect_runtime.effect_runtime_result("runtime.ping", {})["pid"] == original["pid"]
        assert effect_runtime.restart_effect_runtime(wait_for_exit=True)["status"] == "stopped"
        stopped = effect_runtime.collect_effect_runtime_readiness()
        assert stopped["runtime_identity"] is None
        assert stopped["runtime_lifecycle"]["state"] == "stopped"
        monkeypatch.setenv("LOOPX_NODE_BIN", selected)
        restarted = effect_runtime.effect_runtime_result("runtime.ping", {})
        assert restarted["pid"] != original["pid"]
        assert effect_runtime.collect_effect_runtime_readiness(deep=True)["ready"] is True
    finally:
        effect_runtime.restart_effect_runtime(wait_for_exit=True)
