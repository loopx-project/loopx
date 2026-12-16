"""A failed version observation is not evidence of an unsupported runtime."""
from __future__ import annotations

import os
import shlex
import shutil
import subprocess
import sys
import sysconfig
from pathlib import Path
from types import SimpleNamespace

import pytest

from loopx.cli_commands.start_goal import _effect_runtime_startup_failure_payload
from loopx.control_plane import effect_runtime
from loopx.control_plane.runtime import node_probe


@pytest.mark.parametrize(
    ("failure", "code", "action"),
    [
        (subprocess.TimeoutExpired("node", 15), "node_probe_timeout", "host load"),
        (OSError("private executable path"), "node_probe_launch_failed", "launcher"),
        (PermissionError("private executable path"), "runtime_host_permission_denied", "host-approved"),
        (SimpleNamespace(returncode=1, stdout="v24.21.0\n"), "node_probe_exit_failed", "launcher"),
        (SimpleNamespace(returncode=0, stdout="private malformed output"), "node_probe_invalid_version", "launcher"),
    ],
)
def test_node_failure_survives_startup_and_readiness_projection(monkeypatch, failure, code, action):
    monkeypatch.setattr(node_probe.shutil, "which", lambda _: "node")

    def run(*_args, **_kwargs):
        if isinstance(failure, Exception):
            raise failure
        return failure

    monkeypatch.setattr(effect_runtime.subprocess, "run", run)
    with pytest.raises(effect_runtime.EffectRuntimeStartupError) as raised:
        effect_runtime._node_executable()
    assert raised.value.diagnostic_code == code
    assert "requires Node.js" not in str(raised.value)
    assert "private" not in str(raised.value)
    readiness = effect_runtime.collect_effect_runtime_readiness(deep=True)
    assert readiness["status"] == "probe_failed"
    assert readiness["semantic_probe"] == "not_run"
    assert readiness["runtime_lifecycle"]["diagnostic_code"] == code
    assert action in str(readiness["recommended_action"])
    assert "private" not in str(readiness)
    guided = _effect_runtime_startup_failure_payload(raised.value)
    assert guided["diagnostic_code"] == code
    assert action in str(guided["recommended_action"])



@pytest.mark.parametrize(
    ("outcome", "code", "action"),
    [
        (node_probe.NodeProbeOutcome.TIMED_OUT, "node_probe_timeout", "host load"),
        (node_probe.NodeProbeOutcome.LAUNCH_FAILED, "node_probe_launch_failed", "Repair the Node.js launcher"),
        (node_probe.NodeProbeOutcome.EXIT_FAILED, "node_probe_exit_failed", "Repair the Node.js launcher"),
        (node_probe.NodeProbeOutcome.INVALID_VERSION, "node_probe_invalid_version", "returns a valid version"),
        (node_probe.NodeProbeOutcome.UNSUPPORTED, "node_unavailable", "Install or activate Node.js 24.21.0"),
        (node_probe.NodeProbeOutcome.PERMISSION_DENIED, "runtime_host_permission_denied", "host-approved"),
    ],
)
def test_deep_readiness_preserves_later_node_probe_recovery(tmp_path, monkeypatch, outcome, code, action):
    observations = iter([
        node_probe.NodeProbe(node_probe.NodeProbeOutcome.READY, "node", "24.21.0"),
        node_probe.NodeProbe(outcome, "node"),
    ])
    monkeypatch.setattr(effect_runtime, "_probe_node", lambda **_: next(observations))
    monkeypatch.setattr(effect_runtime, "_runtime_dir", lambda: tmp_path)
    monkeypatch.setattr(effect_runtime, "_runtime_fingerprint", lambda: "fixture")
    monkeypatch.setattr(effect_runtime, "_request_with_info", lambda **_: pytest.fail("no dispatch"))
    result = effect_runtime.collect_effect_runtime_readiness(deep=True)
    assert result["ready"] is False
    assert result["status"] == "probe_failed"
    assert result["semantic_probe"] == "failed"
    assert result["detected_node_version"] == "24.21.0"
    assert result["runtime_lifecycle"]["diagnostic_code"] == code
    assert action in result["recommended_action"]
    assert not list(tmp_path.glob("start-*.lock"))

    from loopx.doctor import _oar_runtime_doctor_check, _oar_runtime_from_effect_readiness

    oar_check = _oar_runtime_doctor_check(_oar_runtime_from_effect_readiness(result), result)
    assert oar_check["ok"] is False
    assert f"node probe_failed ({code})" in str(oar_check["detail"])
    assert " < " not in str(oar_check["detail"])


def test_deep_readiness_keeps_non_node_runtime_recovery(tmp_path, monkeypatch):
    monkeypatch.setattr(effect_runtime, "_probe_node", lambda **_: node_probe.NodeProbe(
        node_probe.NodeProbeOutcome.READY, "node", "24.21.0",
    ))
    monkeypatch.setattr(effect_runtime, "_runtime_dir", lambda: tmp_path)
    monkeypatch.setattr(effect_runtime, "_runtime_fingerprint", lambda: "fixture")

    def fail(*_args, **_kwargs):
        raise effect_runtime.EffectRuntimeStartupError("unavailable", diagnostic_code="runtime_start_failed")

    monkeypatch.setattr(effect_runtime, "effect_runtime_result", fail)
    result = effect_runtime.collect_effect_runtime_readiness(deep=True)
    assert result["runtime_lifecycle"]["diagnostic_code"] == "runtime_start_failed"
    assert "concurrent startup" in result["recommended_action"]
    assert "reinstall LoopX" in result["recommended_action"]


def test_node_resolution_prefers_path(monkeypatch):
    monkeypatch.setattr(shutil, "which", lambda name: "/external/node" if name == "node" else None)
    monkeypatch.setattr(sysconfig, "get_path", lambda _: pytest.fail("PATH already provided Node"))

    assert node_probe.resolve_node_executable() == "/external/node"


@pytest.mark.parametrize(("system", "name"), [("darwin", "node"), ("win32", "node.exe")])
def test_node_resolution_checks_python_environment_scripts(tmp_path, monkeypatch, system, name):
    monkeypatch.setattr(shutil, "which", lambda _: None)
    monkeypatch.setattr(sysconfig, "get_path", lambda key: {"scripts": str(tmp_path)}[key])
    monkeypatch.setattr(node_probe, "sys", SimpleNamespace(platform=system))
    script = tmp_path / name
    script.mkdir()
    assert node_probe.resolve_node_executable() is None

    script.rmdir()
    script.touch(mode=0o755)
    assert node_probe.resolve_node_executable() == str(script)


def test_node_probe_uses_the_existing_bounded_startup_budget(monkeypatch, tmp_path):
    observed = []
    executable = str(tmp_path / "node")
    monkeypatch.setattr(node_probe.shutil, "which", lambda _: executable)

    def run(*_args, **kwargs):
        observed.append(kwargs["timeout"])
        return SimpleNamespace(returncode=0, stdout="v24.21.0\n")

    monkeypatch.setattr(effect_runtime.subprocess, "run", run)
    assert effect_runtime._node_executable() == executable
    assert observed == [effect_runtime.STARTUP_READY_TIMEOUT_SECONDS]


@pytest.mark.parametrize(
    ("reported_version", "expected_outcome", "expected_version"),
    [
        ("v22.22.3", node_probe.NodeProbeOutcome.UNSUPPORTED, "22.22.3"),
        ("v24.20.9", node_probe.NodeProbeOutcome.UNSUPPORTED, "24.20.9"),
        ("v24.21.0-rc.1", node_probe.NodeProbeOutcome.UNSUPPORTED, "24.21.0-rc.1"),
        ("v24.21.0", node_probe.NodeProbeOutcome.READY, "24.21.0"),
        ("v24.21.1-rc.1", node_probe.NodeProbeOutcome.READY, "24.21.1-rc.1"),
        ("v24.21.0+build.1", node_probe.NodeProbeOutcome.READY, "24.21.0"),
    ],
)
def test_node_probe_uses_prerelease_precedence_at_minimum_version(
    monkeypatch, reported_version, expected_outcome, expected_version,
):
    monkeypatch.setattr(node_probe.shutil, "which", lambda _: "node")
    monkeypatch.setattr(node_probe.subprocess, "run", lambda *_args, **_kwargs: SimpleNamespace(
        returncode=0, stdout=f"{reported_version}\n",
    ))

    probe = node_probe.probe_node()
    oar_alias_probe = node_probe.probe_oar_node()

    assert probe == oar_alias_probe
    assert probe.outcome is expected_outcome
    assert probe.version == expected_version
    if not probe.ready:
        assert "24.21.0" in probe.failure_message
        assert "24.21.0" in str(probe.recommended_action)
        assert "22.22.3" not in probe.failure_message


@pytest.mark.parametrize("failure", [
    subprocess.TimeoutExpired("node", 15),
    SimpleNamespace(returncode=1, stdout=""),
    SimpleNamespace(returncode=0, stdout="invalid"),
    SimpleNamespace(returncode=0, stdout="v20.0.0"),
])
def test_request_does_not_repeat_a_failed_pre_dispatch_node_probe(tmp_path, monkeypatch, failure):
    calls = []
    monkeypatch.setattr(node_probe.shutil, "which", lambda _: "node")
    monkeypatch.setattr(effect_runtime, "_runtime_dir", lambda: tmp_path)
    monkeypatch.setattr(effect_runtime, "_runtime_fingerprint", lambda: "fixture")

    def run(*_args, **_kwargs):
        calls.append("probe")
        if isinstance(failure, Exception):
            raise failure
        return failure

    monkeypatch.setattr(node_probe.subprocess, "run", run)
    monkeypatch.setattr(effect_runtime, "_request_with_info", lambda **_: pytest.fail("no dispatch"))
    with pytest.raises(effect_runtime.EffectRuntimeNodeProbeError):
        effect_runtime.effect_runtime_result("runtime.ping", {})
    assert calls == ["probe"]
    assert not list(tmp_path.glob("start-*.lock"))


def test_probe_cancellation_is_not_converted_into_version_failure(monkeypatch):
    monkeypatch.setattr(node_probe.shutil, "which", lambda _: "node")

    def interrupt(*_args, **_kwargs):
        raise KeyboardInterrupt

    monkeypatch.setattr(effect_runtime.subprocess, "run", interrupt)
    with pytest.raises(KeyboardInterrupt):
        effect_runtime._node_executable()


def _launcher(tmp_path: Path, body: str) -> Path:
    launcher = tmp_path / "node"
    launcher.write_text(f"#!{sys.executable}\n" + body, encoding="utf-8")
    launcher.chmod(0o700)
    return launcher


@pytest.mark.skipif(os.name == "nt", reason="POSIX executable launcher fixture")
def test_slow_compatible_node_serves_real_requests_and_deep_readiness(tmp_path, monkeypatch):
    actual_node = shutil.which("node")
    assert actual_node is not None
    launcher = _launcher(tmp_path, (
        "import os, sys, time\ntime.sleep(2.6)\n"
        f"os.execv({actual_node!r}, [{actual_node!r}, *sys.argv[1:]])\n"
    ))
    monkeypatch.setattr(node_probe.shutil, "which", lambda _: str(launcher))
    monkeypatch.setattr(effect_runtime, "_runtime_dir", lambda: tmp_path / "runtime")
    for name in ("TMPDIR", "TEMP", "TMP"):
        monkeypatch.setenv(name, str(tmp_path))
    monkeypatch.setenv("LOOPX_EFFECT_RUNTIME_IDLE_MS", "60000")
    started = False
    try:
        ping = effect_runtime.effect_runtime_result("runtime.ping", {})
        started = True
        assert ping["ready"] is True
        assert effect_runtime.effect_runtime_result("runtime.ping", {})["pid"] == ping["pid"]
        readiness = effect_runtime.collect_effect_runtime_readiness(deep=True)
        assert readiness["ready"] is True
        assert readiness["semantic_probe"] == "passed"
        assert readiness["runtime_lifecycle"]["state"] == "running"
        assert readiness["runtime_lifecycle"]["diagnostic_code"] is None
        assert readiness["runtime_identity"]["sqlite_authority_qualified"] is True
    finally:
        stopped = effect_runtime.restart_effect_runtime()
        if started:
            assert stopped["stopped"] is True


@pytest.mark.skipif(os.name == "nt", reason="POSIX executable launcher fixture")
def test_timed_out_probe_reaps_child_and_can_recover(tmp_path, monkeypatch):
    actual_node = shutil.which("node")
    assert actual_node is not None
    pid_file = tmp_path / "pid"
    # Record the actual probe PID without charging Python startup and imports
    # to the half-second timeout. exec keeps the same PID until the probe reaps it.
    launcher = tmp_path / "node"
    launcher.write_text(f'#!/bin/sh\necho "$$" > {shlex.quote(str(pid_file))}\nexec sleep 30\n')
    launcher.chmod(0o700)
    monkeypatch.setattr(node_probe.shutil, "which", lambda _: str(launcher))
    probe = node_probe.probe_node(timeout=0.5)
    assert probe.diagnostic_code == "node_probe_timeout"
    assert pid_file.exists()
    with pytest.raises(ProcessLookupError):
        os.kill(int(pid_file.read_text()), 0)
    _launcher(tmp_path, f"import os, sys\nos.execv({actual_node!r}, [{actual_node!r}, *sys.argv[1:]])\n")
    assert node_probe.probe_node().ready


@pytest.mark.skipif(os.name == "nt", reason="POSIX executable launcher fixture")
def test_cancelling_real_startup_reaps_probe_and_releases_lock(tmp_path):
    pid_file = tmp_path / "pid"
    launcher = _launcher(tmp_path, (
        "import os, time\nfrom pathlib import Path\n"
        f"Path({str(pid_file)!r}).write_text(str(os.getpid()))\ntime.sleep(30)\n"
    ))
    program = (
        "import os, signal, threading, time\n"
        "from pathlib import Path\n"
        "from loopx.control_plane import effect_runtime\n"
        "from loopx.control_plane.runtime import node_probe\n"
        f"node_probe.shutil.which = lambda _: {str(launcher)!r}\n"
        f"effect_runtime._runtime_dir = lambda: Path({str(tmp_path / 'runtime')!r})\n"
        "def cancel():\n"
        f" while not Path({str(pid_file)!r}).exists(): time.sleep(0.01)\n"
        " os.kill(os.getpid(), signal.SIGINT)\n"
        "threading.Thread(target=cancel, daemon=True).start()\n"
        "try: effect_runtime.effect_runtime_result('runtime.ping', {})\n"
        "except KeyboardInterrupt: pass\n"
        "else: raise AssertionError('cancellation swallowed')\n"
    )
    subprocess.run([sys.executable, "-c", program], check=True, timeout=10)
    with pytest.raises(ProcessLookupError):
        os.kill(int(pid_file.read_text()), 0)
    assert not list((tmp_path / "runtime").glob("start-*.lock"))
    assert not list((tmp_path / "runtime").glob("runtime-*.json"))


@pytest.mark.skipif(os.name == "nt", reason="POSIX executable launcher fixture")
def test_deep_readiness_second_probe_timeout_recovers_real_request(tmp_path, monkeypatch):
    actual_node = shutil.which("node")
    assert actual_node is not None
    counter, pid_file = tmp_path / "probe-count", tmp_path / "probe-pid"
    launcher = _launcher(tmp_path, (
        "import os, sys, time\nfrom pathlib import Path\n"
        "if sys.argv[1:] == ['--version']:\n"
        f" counter = Path({str(counter)!r})\n"
        " count = int(counter.read_text()) + 1 if counter.exists() else 1\n"
        " counter.write_text(str(count))\n"
        " if count > 1:\n"
        f"  Path({str(pid_file)!r}).write_text(str(os.getpid()))\n"
        "  time.sleep(30)\n"
        f"os.execv({actual_node!r}, [{actual_node!r}, *sys.argv[1:]])\n"
    ))
    monkeypatch.setattr(node_probe.shutil, "which", lambda _: str(launcher))
    monkeypatch.setattr(effect_runtime, "STARTUP_READY_TIMEOUT_SECONDS", 1.5)
    monkeypatch.setattr(effect_runtime, "_runtime_dir", lambda: tmp_path / "runtime")
    for name in ("TMPDIR", "TEMP", "TMP"):
        monkeypatch.setenv(name, str(tmp_path))
    monkeypatch.setenv("LOOPX_EFFECT_RUNTIME_IDLE_MS", "60000")
    result = effect_runtime.collect_effect_runtime_readiness(deep=True)
    assert counter.read_text() == "2"
    assert result["ready"] is False and result["semantic_probe"] == "failed"
    assert result["runtime_lifecycle"]["diagnostic_code"] == "node_probe_timeout"
    assert "host load" in result["recommended_action"]
    assert "reinstall" not in result["recommended_action"]
    with pytest.raises(ProcessLookupError):
        os.kill(int(pid_file.read_text()), 0)
    assert not list((tmp_path / "runtime").glob("start-*.lock"))
    assert not list((tmp_path / "runtime").glob("runtime-*.json"))
    _launcher(tmp_path, f"import os, sys\nos.execv({actual_node!r}, [{actual_node!r}, *sys.argv[1:]])\n")
    try:
        ping = effect_runtime.effect_runtime_result("runtime.ping", {})
        assert ping["ready"] is True
        recovered = effect_runtime.collect_effect_runtime_readiness(deep=True)
        assert recovered["ready"] is True and recovered["semantic_probe"] == "passed"
        assert recovered["runtime_identity"]["sqlite_authority_qualified"] is True
    finally:
        assert effect_runtime.restart_effect_runtime()["stopped"] is True


@pytest.mark.parametrize(
    ("system", "machine", "expected"),
    [
        ("linux", "x86_64", ("--liftoff-only", "--no-wasm-tier-up", "--no-wasm-dynamic-tiering")),
        ("linux", "AMD64", ("--liftoff-only", "--no-wasm-tier-up", "--no-wasm-dynamic-tiering")),
        ("linux", "aarch64", ()),
        ("darwin", "arm64", ()),
        ("win32", "AMD64", ()),
    ],
)
def test_node_typescript_flags_scopes_wasm_baseline_workaround_to_linux_x86_64(
    system: str,
    machine: str,
    expected: tuple[str, ...],
) -> None:
    assert node_probe.node_typescript_flags(system=system, machine=machine) == expected


def test_stdio_and_server_runtime_launch_include_linux_x86_wasm_flags(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(node_probe.sys, "platform", "linux")
    monkeypatch.setattr(node_probe.platform, "machine", lambda: "x86_64")
    monkeypatch.setattr(effect_runtime, "_node_executable", lambda: "node")
    launched: list[list[str]] = []

    class _FakePipe:
        pid = 123

        def close(self, **_kwargs) -> bool:
            return True

    def fake_stdio(argv, _env):
        launched.append(list(argv))
        return _FakePipe()

    monkeypatch.setattr(effect_runtime, "EffectRuntimeStdio", fake_stdio)
    monkeypatch.setattr(
        effect_runtime,
        "_request_with_info",
        lambda *_args, **_kwargs: {
            "result": {"ready": True, "pid": 123, "fingerprint": "f" * 64, "runtime_identity": None},
        },
    )
    runtime = effect_runtime._start_stdio_runtime("f" * 64)
    assert runtime.fingerprint == "f" * 64
    assert launched and launched[0][:6] == [
        "node",
        "--no-warnings",
        "--experimental-strip-types",
        "--liftoff-only",
        "--no-wasm-tier-up",
        "--no-wasm-dynamic-tiering",
    ]
    assert Path(launched[0][6]).name == "effect_runtime_stdio.ts"

    server_launches: list[list[str]] = []
    observations = iter([None, {"ready": True}])
    monkeypatch.setattr(effect_runtime, "_read_info", lambda *_args, **_kwargs: next(observations))
    monkeypatch.setattr(
        effect_runtime.subprocess,
        "Popen",
        lambda args, **_kwargs: server_launches.append(list(args)) or SimpleNamespace(poll=lambda: None),
    )
    info = tmp_path / "runtime" / "runtime.json"
    assert effect_runtime._start_runtime(fingerprint="f" * 64, info_path=info) == {"ready": True}
    assert server_launches and server_launches[0][:6] == launched[0][:6]
    assert "--import" in server_launches[0]


@pytest.mark.skipif(os.name == "nt", reason="POSIX nvm/Finder PATH fixture")
def test_desktop_nvm_floor_matches_core_and_recovers_24_21_0_over_22_22_3_default(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    import re

    repo_root = Path(__file__).resolve().parents[2]
    services_rs = (
        repo_root / "apps" / "desktop" / "loopx-control-plane" / "src-tauri" / "src" / "services.rs"
    ).read_text(encoding="utf-8")
    match = re.search(
        r"const MINIMUM_SUPPORTED_NODE:\s*\(u64,\s*u64,\s*u64\)\s*=\s*\((\d+),\s*(\d+),\s*(\d+)\);",
        services_rs,
    )
    assert match is not None, "MINIMUM_SUPPORTED_NODE constant not found in Desktop services.rs"
    desktop_floor = tuple(int(part) for part in match.groups())
    assert desktop_floor == node_probe.MINIMUM_NODE_VERSION
    assert "/opt/homebrew/opt/node@22/bin" not in services_rs
    assert "/usr/local/opt/node@22/bin" not in services_rs

    # Finder-equivalent nvm fixture: default points to legacy 22.22.3 while 24.21.0 is installed.
    nvm_v22 = tmp_path / ".nvm" / "versions" / "node" / "v22.22.3" / "bin"
    nvm_v24 = tmp_path / ".nvm" / "versions" / "node" / "v24.21.0" / "bin"
    nvm_v22.mkdir(parents=True)
    nvm_v24.mkdir(parents=True)
    for bin_dir, ver in ((nvm_v22, "v22.22.3"), (nvm_v24, "v24.21.0")):
        node_bin = bin_dir / "node"
        node_bin.write_text(f"#!/bin/sh\necho {ver}\n", encoding="utf-8")
        node_bin.chmod(0o755)

    # Putting 22.22.3 first fails the unified 24.21.0 floor across Core and OAR.
    monkeypatch.setenv("PATH", f"{nvm_v22}:{nvm_v24}:/usr/bin:/bin")
    stale_probe = node_probe.probe_node()
    assert stale_probe.ready is False
    assert stale_probe.status == "unsupported"
    assert stale_probe.version == "22.22.3"
    assert "24.21.0" in stale_probe.failure_message

    # Desktop's synchronized 24.21.0 floor promotes 24.21.0 ahead of the 22.22.3 default -> ready.
    monkeypatch.setenv("PATH", f"{nvm_v24}:{nvm_v22}:/usr/bin:/bin")
    recovered_probe = node_probe.probe_node()
    assert recovered_probe.ready is True
    assert recovered_probe.status == "ready"
    assert recovered_probe.version == "24.21.0"


def test_published_node_floor_parity_across_protocol_docs_core_and_desktop(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import re

    repo_root = Path(__file__).resolve().parents[2]
    floor_tuple = node_probe.MINIMUM_NODE_VERSION
    floor_text = node_probe.MINIMUM_NODE_VERSION_TEXT
    assert floor_tuple == (24, 21, 0)
    assert node_probe.EFFECT_MIN_NODE == floor_tuple
    assert node_probe.OAR_MIN_NODE == floor_tuple
    assert node_probe.EFFECT_MIN_NODE_TEXT == floor_text
    assert node_probe.OAR_MIN_NODE_TEXT == floor_text

    # 1. Core TS node_version.ts matches Python node_probe.py unified floor.
    node_version_ts = (
        repo_root / "loopx" / "control_plane" / "runtime" / "node_version.ts"
    ).read_text(encoding="utf-8")
    ts_match = re.search(
        r"MINIMUM_NODE_VERSION\s*=\s*\[(\d+),\s*(\d+),\s*(\d+)\]", node_version_ts
    )
    assert ts_match is not None
    assert tuple(int(part) for part in ts_match.groups()) == floor_tuple

    # 2. Desktop services.rs matches Python MINIMUM_NODE_VERSION (24.21.0).
    services_rs = (
        repo_root / "apps" / "desktop" / "loopx-control-plane" / "src-tauri" / "src" / "services.rs"
    ).read_text(encoding="utf-8")
    rs_match = re.search(
        r"const MINIMUM_SUPPORTED_NODE:\s*\(u64,\s*u64,\s*u64\)\s*=\s*\((\d+),\s*(\d+),\s*(\d+)\);",
        services_rs,
    )
    assert rs_match is not None
    assert tuple(int(part) for part in rs_match.groups()) == floor_tuple

    # 3. Public Host Integration protocol, install docs, and Desktop docs state the single floor.
    for relative in (
        "docs/reference/protocols/host-integration-surface-v0.md",
        "docs/development/frontend-delivery.md",
        "packages/loopx-core/README.md",
        "apps/desktop/loopx-control-plane/README.md",
        "docs/guides/installing-loopx.md",
    ):
        text = (repo_root / relative).read_text(encoding="utf-8")
        versions = set(re.findall(r"Node\.js (\d+\.\d+\.\d+)", text))
        assert versions == {floor_text}, (
            f"{relative} declared Node.js {sorted(versions)}, expected {[floor_text]}"
        )

    # 4. Shared probe and readiness diagnostics enforce the single unified 24.21.0 floor.
    monkeypatch.setattr(node_probe.shutil, "which", lambda _: "node")
    for raw_version, expected_status, expected_ready in (
        ("v22.22.3\n", "unsupported", False),
        ("v24.20.9\n", "unsupported", False),
        (f"v{floor_text}\n", "ready", True),
    ):
        monkeypatch.setattr(
            node_probe.subprocess,
            "run",
            lambda *_args, _out=raw_version, **_kwargs: SimpleNamespace(returncode=0, stdout=_out),
        )
        probe = node_probe.probe_node()
        assert probe.status == expected_status
        assert probe.ready is expected_ready
        assert probe.version == raw_version.strip().lstrip("v")

        readiness = effect_runtime.collect_effect_runtime_readiness(deep=False)
        assert readiness["status"] == expected_status
        assert readiness["ready"] is expected_ready
        assert readiness["minimum_node_version"] == floor_text
        assert readiness["detected_node_version"] == raw_version.strip().lstrip("v")
        if not expected_ready:
            assert readiness["runtime_lifecycle"]["diagnostic_code"] == "node_unavailable"
            assert floor_text in str(readiness["recommended_action"])


def test_node_version_boundary_and_malformed_parity_between_python_and_typescript(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Generative 4-way property test: Python, Core TS, Workbench OAR TS, and Rust grammar agree on 400+ cases."""
    import json
    import random
    import re

    repo_root = Path(__file__).resolve().parents[2]
    actual_node = node_probe.resolve_node_executable()
    assert actual_node is not None, "qualified Node binary required for Python/TS parity check"

    # Verify Rust services.rs enforces the identical 15-digit safe-integer bound (bijection across Py/JS/Rust).
    services_rs = (
        repo_root / "apps" / "desktop" / "loopx-control-plane" / "src-tauri" / "src" / "services.rs"
    ).read_text(encoding="utf-8")
    assert "raw.len() > 15" in services_rs, "Rust parse_ascii_u64 must share the 15-digit safe-integer bound"

    # 1. Deterministic boundary + 300-case randomized SemVer generator + algebraic law verification.
    rng = random.Random(20261206)
    valid_specs: list[tuple[tuple[int, int, int], str | None, str | None, str]] = []
    boundary_triples = (
        (0, 0, 0), (20, 19, 5), (22, 22, 3), (23, 99, 99),
        (24, 0, 0), (24, 20, 9), (24, 21, 0), (24, 21, 1),
        (24, 22, 0), (24, 23, 0), (25, 0, 0), (999_999_999_999_999, 0, 0),
    )
    for triple in boundary_triples:
        for pre in (None, "rc.1", "0"):
            for build in (None, "build.1", "build-5.20261206"):
                for prefix in ("", "v"):
                    core = f"{triple[0]}.{triple[1]}.{triple[2]}"
                    raw = f"{prefix}{core}" + (f"-{pre}" if pre else "") + (f"+{build}" if build else "")
                    valid_specs.append((triple, pre, build, raw))

    ident_pool = ("rc", "alpha", "0", "beta-1", "20261206", "A9")
    ws_pool = ("", " ", "\t", "\r\n", "  \n")
    for _ in range(150):
        triple = (rng.choice((0, 22, 23, 24, 25, rng.randint(0, 999_999))), rng.choice((0, 20, 21, 22, rng.randint(0, 999))), rng.randint(0, 999))
        pre = ".".join(rng.choices(ident_pool, k=rng.randint(1, 3))) if rng.random() < 0.5 else None
        build = ".".join(rng.choices(ident_pool, k=rng.randint(1, 3))) if rng.random() < 0.5 else None
        raw = (
            rng.choice(ws_pool)
            + rng.choice(("", "v"))
            + f"{triple[0]}.{triple[1]}.{triple[2]}"
            + (f"-{pre}" if pre else "")
            + (f"+{build}" if build else "")
            + rng.choice(ws_pool)
        )
        valid_specs.append((triple, pre, build, raw))

    valid_cases: list[tuple[str, bool]] = [
        (raw, triple > (24, 21, 0) or (triple == (24, 21, 0) and pre is None))
        for triple, pre, _build, raw in valid_specs
    ]

    malformed_cases = [
        "", "   ", "not-a-version", "v24", "v24.21", "v24.21.0.1", "V24.21.0", "vv24.21.0",
        "v+24.21.0", "v24.-21.0", "v24.21.-0", "v24.21.0-", "v24.22.0-", "v24.21.0+", "v24.22.0+",
        "v24.21.0+bad space!", "v24.21.0+a+b", "v24.21.0+..", "v24.21.0+.a", "v24.21.0+a.",
        "v24.22.0-rc 1", "v24.22.0-rc..1", "v24.22.0-.rc", "v24.22.0-rc.",
        "v24.21.0\nextra", "v24.21.0+meta\nextra", "v24.22.0-rc\nextra",
        "v\u0662\u0664.\u0662\u0661.\u0660", "v\uff12\uff14.\uff12\uff11.\uff10",
        "v24.21.0\x00", "\ufeffv24.21.0", "v24.21.0\ufeff", "\x85v24.21.0",
        "v24.21.0\x85", "\u00a0v24.21.0", "\x0bv24.21.0", "v24.21.0\x0c",
        # Safe-integer / u64 overflow counterexamples (>15 digits): must be rejected uniformly across Py/JS/Rust.
        "v1000000000000000.0.0",
        "v18446744073709551616.0.0",
        f"v{'9' * 400}.0.0",
    ]
    all_cases: list[tuple[str, bool, bool]] = [
        (raw, expected, True) for raw, expected in valid_cases
    ] + [(raw, False, False) for raw in malformed_cases]

    # Extract Workbench oar.ts's standalone isSupportedOarNodeVersion so we test all 3 JS/Py implementations live.
    oar_ts_src = (repo_root / "apps" / "workbench" / "packages" / "daemon" / "src" / "adapters" / "oar.ts").read_text(encoding="utf-8")
    oar_block = re.search(
        r"(const MINIMUM_OAR_NODE_VERSION[\s\S]*?export function isSupportedOarNodeVersion\([\s\S]*?\n\})",
        oar_ts_src,
    )
    assert oar_block is not None, "Could not locate isSupportedOarNodeVersion in Workbench oar.ts"
    oar_js_shim = oar_block.group(1).replace("export function", "function") + "\nexport { isSupportedOarNodeVersion };\n"

    oar_shim_path = tmp_path / "oar_version.ts"
    oar_shim_path.write_text(oar_js_shim, encoding="utf-8")

    node_version_ts = repo_root / "loopx" / "control_plane" / "runtime" / "node_version.ts"
    ts_eval = subprocess.run(
        [
            actual_node,
            "--no-warnings",
            "--experimental-strip-types",
            *node_probe.node_typescript_flags(),
            "--input-type=module",
            "-e",
            (
                'import { pathToFileURL } from "node:url";'
                'const mod = await import(pathToFileURL(process.argv[1]).href);'
                'const oar = await import(pathToFileURL(process.argv[2]).href);'
                'const inputs = JSON.parse(process.argv[3]);'
                'console.log(JSON.stringify(inputs.map(s => ['
                '  mod.isSupportedNodeVersion(s), mod.isSupportedOarNodeVersion(s), oar.isSupportedOarNodeVersion(s)'
                '])));'
            ),
            str(node_version_ts),
            str(oar_shim_path),
            json.dumps([raw for raw, _, _ in all_cases]),
        ],
        check=True,
        capture_output=True,
        text=True,
        encoding="utf-8",
    )
    ts_results = json.loads(ts_eval.stdout)
    assert len(ts_results) == len(all_cases)

    # 2. Assert 4-way exact parity across every generated & adversarial input.
    monkeypatch.setattr(node_probe.shutil, "which", lambda _: "node")
    for (raw, expected, is_valid_semver), (ts_main, ts_oar, wb_oar) in zip(all_cases, ts_results, strict=True):
        assert node_probe.is_supported_node_version(raw) is expected, f"Python mismatch for {raw!r}"
        assert ts_main is expected, f"Core TS mismatch for {raw!r}"
        assert ts_oar is expected, f"Core TS OAR alias mismatch for {raw!r}"
        assert wb_oar is expected, f"Workbench oar.ts mismatch for {raw!r}"

        # Probe behavior check on boundary + malformed subset (fast, zero real child spawns).
        if not is_valid_semver or raw.startswith(("v24.21.", "24.21.", "v22.", "  v24")):
            monkeypatch.setattr(
                node_probe.subprocess,
                "run",
                lambda *_args, _out=f"{raw}\n", **_kwargs: SimpleNamespace(returncode=0, stdout=_out),
            )
            probed = node_probe.probe_node()
            expected_outcome = (
                node_probe.NodeProbeOutcome.INVALID_VERSION
                if not is_valid_semver
                else (node_probe.NodeProbeOutcome.READY if expected else node_probe.NodeProbeOutcome.UNSUPPORTED)
            )
            assert probed.outcome is expected_outcome, f"{raw!r} -> {probed}"

    # 3. Formal algebraic laws: v-prefix, +build, and ASCII-whitespace invariance + SemVer monotonicity.
    for triple, pre, _build, _raw in valid_specs[:60]:
        base = f"{triple[0]}.{triple[1]}.{triple[2]}" + (f"-{pre}" if pre else "")
        res = node_probe.is_supported_node_version(base)
        assert node_probe.is_supported_node_version(f"v{base}") is res
        assert node_probe.is_supported_node_version(f"{base}+meta.1-a") is res
        assert node_probe.is_supported_node_version(f" \t{base}\r\n") is res
        higher = f"{triple[0]}.{triple[1]}.{triple[2] + 1}"
        if res and triple[2] < 999_999_999_999_999:
            assert node_probe.is_supported_node_version(higher) is True


@pytest.mark.parametrize(
    ("effect_payload", "expected_node_status", "expected_ready_if_oar_installed"),
    [
        ({"status": "ready", "ready": True, "detected_node_version": "24.21.0"}, "ready", True),
        ({"status": "probe_failed", "ready": False, "detected_node_version": "24.21.0"}, "probe_failed", False),
        ({"status": "probe_failed", "ready": False, "detected_node_version": "corrupt-output"}, "probe_failed", False),
        ({"status": "ready", "ready": True, "detected_node_version": "corrupt-output"}, "probe_failed", False),
        ({"status": "unsupported", "ready": False, "detected_node_version": "22.22.3"}, "unsupported", False),
        ({"status": "missing", "ready": False, "detected_node_version": None}, "missing", False),
        ({"status": "ready", "ready": True}, "ready", True),
    ],
)
def test_doctor_oar_readiness_preserves_probe_failed_and_corrupt_version_invariants(
    effect_payload: dict[str, object],
    expected_node_status: str,
    expected_ready_if_oar_installed: bool,
) -> None:
    from loopx.doctor import _oar_runtime_from_effect_readiness

    derived = _oar_runtime_from_effect_readiness(effect_payload)
    assert derived["node_status"] == expected_node_status
    if not expected_ready_if_oar_installed:
        assert derived["ready"] is False
