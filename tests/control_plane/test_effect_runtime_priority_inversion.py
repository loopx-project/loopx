"""Guards against deprioritized callers poisoning the shared Effect daemon."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from loopx.control_plane import effect_runtime
from loopx.control_plane.runtime import process_priority

_REPO_ROOT = Path(__file__).resolve().parents[2]


def test_should_avoid_publishing_shared_runtime_detects_nice_and_idle_ioprio(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("LOOPX_EFFECT_RUNTIME_TRANSPORT", raising=False)
    monkeypatch.setattr(process_priority.os, "name", "posix")
    monkeypatch.setattr(process_priority.os, "PRIO_PROCESS", 0, raising=False)
    monkeypatch.setattr(process_priority, "_linux_ioprio_class", lambda _pid=0: 0)
    monkeypatch.setattr(process_priority.os, "getpriority", lambda _which, _who: 0, raising=False)
    assert process_priority.should_avoid_publishing_shared_runtime() is False

    monkeypatch.setattr(process_priority.os, "getpriority", lambda _which, _who: 19)
    assert process_priority.should_avoid_publishing_shared_runtime() is True

    # Explicit transport pin overrides the automatic deprioritized fallback.
    monkeypatch.setenv("LOOPX_EFFECT_RUNTIME_TRANSPORT", "tcp")
    assert process_priority.should_avoid_publishing_shared_runtime() is False

    monkeypatch.delenv("LOOPX_EFFECT_RUNTIME_TRANSPORT", raising=False)
    monkeypatch.setattr(process_priority.os, "getpriority", lambda _which, _who: 0)
    monkeypatch.setattr(
        process_priority, "_linux_ioprio_class", lambda _pid=0: process_priority._IOPRIO_CLASS_IDLE
    )
    assert process_priority.should_avoid_publishing_shared_runtime() is True

    # Non-POSIX hosts never route to POSIX stdio fallback.
    monkeypatch.setattr(process_priority.os, "name", "nt")
    assert process_priority.should_avoid_publishing_shared_runtime() is False


def test_deprioritized_caller_uses_stdio_instead_of_starting_shared_daemon(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.delenv("LOOPX_EFFECT_RUNTIME_TRANSPORT", raising=False)
    monkeypatch.setattr(effect_runtime, "_runtime_fingerprint_for_request", lambda: "f" * 64)
    monkeypatch.setattr(effect_runtime, "_runtime_info_path", lambda _fp: tmp_path / "runtime.json")
    monkeypatch.setattr(effect_runtime, "_runtime_info_for_request", lambda *_a, **_kw: None)
    monkeypatch.setattr(effect_runtime, "_should_avoid_publishing_shared_runtime", lambda: True)

    started: list[str] = []
    stdio_calls: list[str] = []

    def fake_start(**_kwargs: object) -> dict[str, object]:
        started.append("start")
        raise AssertionError("_start_runtime must not run for deprioritized caller")

    def fake_stdio(fingerprint: str, **kwargs: object) -> dict[str, object]:
        stdio_calls.append(f"{fingerprint[:8]}:{kwargs['method']}")
        return {"ok": True, "result": {"ready": True}}

    monkeypatch.setattr(effect_runtime, "_start_runtime", fake_start)
    monkeypatch.setattr(effect_runtime, "_request_stdio_runtime", fake_stdio)

    result = effect_runtime.effect_runtime_request("runtime.ping", {})
    assert result == {"ok": True, "result": {"ready": True}}
    assert started == []
    assert stdio_calls == ["ffffffff:runtime.ping"]


def test_deprioritized_caller_reuses_already_running_shared_daemon(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.delenv("LOOPX_EFFECT_RUNTIME_TRANSPORT", raising=False)
    monkeypatch.setattr(effect_runtime, "_runtime_fingerprint_for_request", lambda: "e" * 64)
    monkeypatch.setattr(effect_runtime, "_runtime_info_path", lambda _fp: tmp_path / "runtime.json")
    existing_info = {"host": "127.0.0.1", "port": 12345, "token": "tok", "pid": os.getpid()}
    monkeypatch.setattr(effect_runtime, "_runtime_info_for_request", lambda *_a, **_kw: existing_info)
    monkeypatch.setattr(effect_runtime, "_should_avoid_publishing_shared_runtime", lambda: True)

    tcp_calls: list[str] = []

    def fake_request_with_info(info: object, **kwargs: object) -> dict[str, object]:
        assert info is existing_info
        tcp_calls.append(str(kwargs["method"]))
        return {"ok": True, "result": {"ready": True}}

    def fail_stdio(*_args: object, **_kwargs: object) -> dict[str, object]:
        raise AssertionError("stdio must not be used when a shared daemon is already live")

    monkeypatch.setattr(effect_runtime, "_request_with_info", fake_request_with_info)
    monkeypatch.setattr(effect_runtime, "_request_stdio_runtime", fail_stdio)

    result = effect_runtime.effect_runtime_request("runtime.ping", {})
    assert result == {"ok": True, "result": {"ready": True}}
    assert tcp_calls == ["runtime.ping"]


@pytest.mark.skipif(os.name != "posix" or not hasattr(os, "nice"), reason="POSIX os.nice required")
def test_nice_19_subprocess_succeeds_without_publishing_shared_locator(tmp_path: Path) -> None:
    env = os.environ.copy()
    env.pop("LOOPX_EFFECT_RUNTIME_TRANSPORT", None)
    env["TMPDIR"] = str(tmp_path)
    env["PYTHONPATH"] = str(_REPO_ROOT)
    script = (
        "import json, os, tempfile; "
        "os.nice(19); "
        f"assert tempfile.gettempdir() == {str(tmp_path)!r}, tempfile.gettempdir(); "
        "from loopx.control_plane.effect_runtime import effect_runtime_result; "
        "print(json.dumps(effect_runtime_result('runtime.ping', {})))"
    )
    completed = subprocess.run(
        [sys.executable, "-c", script],
        env=env,
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert completed.returncode == 0, completed.stderr
    payload = json.loads(completed.stdout.strip())
    assert payload.get("ready") is True
    # No shared TCP runtime locator was created under TMPDIR.
    published_locators = list(tmp_path.rglob("runtime-*.json"))
    assert published_locators == [], f"unexpected shared daemon locator(s): {published_locators}"


def test_reset_child_idle_ioprio_ignores_non_integer_and_non_idle_pids(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert process_priority.reset_child_idle_ioprio(None) is False
    assert process_priority.reset_child_idle_ioprio(True) is False
    assert process_priority.reset_child_idle_ioprio(0) is False
    monkeypatch.setattr(process_priority, "_linux_ioprio_class", lambda _pid=0: 0)
    assert process_priority.reset_child_idle_ioprio(os.getpid()) is False


@pytest.mark.skipif(
    sys.platform != "linux" or shutil.which("ionice") is None,
    reason="Linux ionice required",
)
def test_ionice_idle_subprocess_succeeds_without_publishing_shared_locator(tmp_path: Path) -> None:
    env = os.environ.copy()
    env.pop("LOOPX_EFFECT_RUNTIME_TRANSPORT", None)
    env["TMPDIR"] = str(tmp_path)
    env["PYTHONPATH"] = str(_REPO_ROOT)
    script = (
        "import json, tempfile; "
        f"assert tempfile.gettempdir() == {str(tmp_path)!r}, tempfile.gettempdir(); "
        "from loopx.control_plane.effect_runtime import effect_runtime_result; "
        "print(json.dumps(effect_runtime_result('runtime.ping', {})))"
    )
    completed = subprocess.run(
        ["ionice", "-c", "3", "env", f"TMPDIR={tmp_path}", sys.executable, "-c", script],
        env=env,
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert completed.returncode == 0, completed.stderr
    payload = json.loads(completed.stdout.strip())
    assert payload.get("ready") is True
    published_locators = list(tmp_path.rglob("runtime-*.json"))
    assert published_locators == [], f"unexpected shared daemon locator(s): {published_locators}"


@pytest.mark.skipif(os.name != "posix", reason="POSIX pipes")
@pytest.mark.parametrize("pinned", [False, True], ids=["automatic", "explicit"])
def test_private_runtime_readiness_and_restart(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, pinned: bool,
) -> None:
    monkeypatch.setattr(effect_runtime, "_runtime_dir", lambda: tmp_path / "runtime")
    monkeypatch.setattr(process_priority, "_caller_is_deprioritized", lambda: True)
    monkeypatch.delenv("LOOPX_EFFECT_RUNTIME_TRANSPORT", raising=False)
    if pinned:
        monkeypatch.setenv("LOOPX_EFFECT_RUNTIME_TRANSPORT", "stdio")
    try:
        deep = effect_runtime.collect_effect_runtime_readiness(deep=True)
        assert deep["semantic_probe"] == "passed", deep
        ping = effect_runtime.effect_runtime_result("runtime.ping", {})
        identity = effect_runtime.runtime_identity_from_info(ping)
        assert identity and identity["node_version"]
        for snapshot in (deep, effect_runtime.collect_effect_runtime_readiness()):
            assert snapshot["runtime_identity"] == identity
            lifecycle = snapshot["runtime_lifecycle"]
            assert lifecycle["transport"] == "stdio"
            assert lifecycle["state"] == "running"
            assert lifecycle["recorded_pid_alive"] is True
            assert lifecycle["idle_shutdown"] is False
        child = effect_runtime._stdio_runtime
        assert child and child.pipe.pid == ping["pid"]
        if not pinned:
            with monkeypatch.context() as other:
                other.setattr(effect_runtime, "_runtime_fingerprint", lambda: "a" * 64)
                assert effect_runtime.collect_effect_runtime_readiness()["runtime_identity"] is None
                assert effect_runtime.restart_effect_runtime()["status"] == "not_running"
                assert child.pipe.alive
        result = effect_runtime.restart_effect_runtime()
        assert result["status"] == "stopped"
        assert result["transport"] == "stdio"
        assert result["previous_runtime_identity"] == identity
        assert not child.pipe.alive
        assert effect_runtime.collect_effect_runtime_readiness()["runtime_lifecycle"]["state"] == "stopped"
        assert effect_runtime.restart_effect_runtime()["status"] == "not_running"
    finally:
        monkeypatch.setenv("LOOPX_EFFECT_RUNTIME_TRANSPORT", "stdio")
        effect_runtime.restart_effect_runtime()


@pytest.mark.skipif(os.name != "posix", reason="POSIX pipes")
def test_shared_runtime_takes_precedence_over_live_fallback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(effect_runtime, "_runtime_dir", lambda: tmp_path / "runtime")
    monkeypatch.setattr(process_priority, "_caller_is_deprioritized", lambda: True)
    monkeypatch.delenv("LOOPX_EFFECT_RUNTIME_TRANSPORT", raising=False)
    try:
        private = effect_runtime.effect_runtime_result("runtime.ping", {})
        with monkeypatch.context() as tcp:
            tcp.setenv("LOOPX_EFFECT_RUNTIME_TRANSPORT", "tcp")
            shared = effect_runtime.effect_runtime_result("runtime.ping", {})
        assert shared["pid"] != private["pid"]
        assert effect_runtime.effect_runtime_result("runtime.ping", {}) == shared
        snapshot = effect_runtime.collect_effect_runtime_readiness(deep=True)
        assert snapshot["runtime_lifecycle"]["idle_shutdown"] is True
        assert snapshot["runtime_lifecycle"]["locator_state"] == "valid"
        assert effect_runtime.restart_effect_runtime(wait_for_exit=True)["status"] == "stopped"
        assert effect_runtime.effect_runtime_result("runtime.ping", {}) == private
        assert effect_runtime.restart_effect_runtime()["status"] == "stopped"
    finally:
        for transport in ("tcp", "stdio"):
            monkeypatch.setenv("LOOPX_EFFECT_RUNTIME_TRANSPORT", transport)
            effect_runtime.restart_effect_runtime(wait_for_exit=True)
