"""Property and regression tests for explicit ``LOOPX_NODE_BIN`` direct pass-through."""
from __future__ import annotations

import os
import random
import shutil
import subprocess
import sysconfig
from pathlib import Path
from types import SimpleNamespace

import pytest

from loopx import entrypoint, usage_ping
from loopx.control_plane import effect_runtime
from loopx.control_plane.runtime import node_probe

REPO_ROOT = Path(__file__).resolve().parents[2]


def _write_node_script(path: Path, body: str, *, mode: int = 0o755) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(body, encoding="utf-8")
    path.chmod(mode)
    return path


def test_loopx_node_bin_takes_precedence_over_path_and_scripts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    if os.name == "nt":
        custom = _write_node_script(tmp_path / "bundled" / "loopx-node.cmd", "@echo off\necho v24.23.0\n")
    else:
        custom = _write_node_script(tmp_path / "bundled" / "loopx-node", "#!/bin/sh\necho v24.23.0\n")
    monkeypatch.setenv("LOOPX_NODE_BIN", str(custom))
    monkeypatch.setattr(node_probe.shutil, "which", lambda _: pytest.fail("PATH must not be consulted"))
    monkeypatch.setattr(sysconfig, "get_path", lambda _: pytest.fail("scripts dir must not be consulted"))

    assert node_probe.resolve_node_executable() == str(custom)

    probe = node_probe.probe_node()
    oar_probe = node_probe.probe_oar_node()
    assert probe == oar_probe
    assert probe.ready is True
    assert probe.outcome is node_probe.NodeProbeOutcome.READY
    assert probe.executable == str(custom)
    assert probe.version == "24.23.0"


@pytest.mark.skipif(os.name == "nt", reason="POSIX executable fixture")
@pytest.mark.parametrize("configured", ["./bundled/loopx-node", "loopx-node"])
def test_explicit_node_can_launch_from_a_different_working_directory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, configured: str,
) -> None:
    monkeypatch.chdir(tmp_path)
    _write_node_script(tmp_path / "bundled" / "loopx-node", "#!/bin/sh\necho v24.23.0\n")
    monkeypatch.setenv("PATH", "bundled")
    monkeypatch.setenv("LOOPX_NODE_BIN", configured)
    probe = node_probe.probe_node()
    assert probe.ready and probe.executable
    daemon_dir = tmp_path / "daemon"
    daemon_dir.mkdir()
    observed = subprocess.check_output([probe.executable, "--version"], cwd=daemon_dir, text=True)
    assert observed.strip() == "v24.23.0"


@pytest.mark.parametrize("blank_value", [None, "", "   ", "\t  \t"])
def test_blank_or_unset_loopx_node_bin_falls_back_to_path(
    monkeypatch: pytest.MonkeyPatch, blank_value: str | None,
) -> None:
    if blank_value is None:
        monkeypatch.delenv("LOOPX_NODE_BIN", raising=False)
    else:
        monkeypatch.setenv("LOOPX_NODE_BIN", blank_value)
    monkeypatch.setattr(node_probe.shutil, "which", lambda name: "/host/node" if name == "node" else None)

    assert node_probe.resolve_node_executable() == "/host/node"
    action = node_probe.node_probe_remediation("node_unavailable")
    assert action and "on PATH" in action and "LOOPX_NODE_BIN" not in action


@pytest.mark.skipif(os.name == "nt", reason="POSIX permissions and symlink fixtures")
def test_missing_non_executable_directory_symlink_and_malformed_loopx_node_bin_fail_closed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Provide a healthy Node 24 on PATH to prove explicit LOOPX_NODE_BIN NEVER falls back.
    healthy_path_dir = tmp_path / "healthy-path"
    _write_node_script(healthy_path_dir / "node", "#!/bin/sh\necho v24.23.0\n", mode=0o755)
    monkeypatch.setenv("PATH", str(healthy_path_dir))

    non_exec = _write_node_script(tmp_path / "non-exec" / "loopx-node", "#!/bin/sh\necho v24.23.0\n", mode=0o644)
    directory = tmp_path / "dir-as-node"
    directory.mkdir()
    dangling = tmp_path / "dangling-loopx-node"
    dangling.symlink_to(tmp_path / "does-not-exist")
    fifo = tmp_path / "fifo-node"
    os.mkfifo(fifo)

    bad_candidates = [
        ("missing_abs", str(tmp_path / "private-secret" / "missing-loopx-node")),
        ("missing_rel", "./nonexistent-loopx-node"),
        ("non_executable", str(non_exec)),
        ("directory", str(directory)),
        ("dangling_symlink", str(dangling)),
        ("fifo", str(fifo)),
        ("newline_only", "\n"),
        ("trailing_newline", f"{healthy_path_dir / 'node'}\n"),
        ("carriage_return", f"{healthy_path_dir / 'node'}\r"),
        ("flag_like_bare_name", "--version"),
        ("nonexistent_bare_name", "loopx-definitely-missing-node-bin"),
        ("leading_space_path", f" {healthy_path_dir / 'node'}"),
    ]

    for label, candidate in bad_candidates:
        monkeypatch.setenv("LOOPX_NODE_BIN", candidate)
        assert node_probe.resolve_node_executable() is None, f"{label}: must fail closed"
        probe = node_probe.probe_node()
        oar_probe = node_probe.probe_oar_node()
        assert probe == oar_probe, f"{label}: probe_node and probe_oar_node must stay in parity"
        assert probe.ready is False, f"{label}: must not be ready"
        assert probe.outcome is node_probe.NodeProbeOutcome.MISSING, f"{label}: unexpected outcome {probe}"
        assert probe.executable is None, f"{label}: failed lookup must not leak executable"
        assert probe.status == "missing"
        assert probe.diagnostic_code == "node_unavailable"
        assert probe.recommended_action and "LOOPX_NODE_BIN" in probe.recommended_action
        assert "private-secret" not in probe.failure_message
        assert "private-secret" not in str(probe.recommended_action)

    # Embedded NUL cannot live in POSIX os.environ, so verify the internal resolver directly.
    assert node_probe._resolve_explicit_node_executable(f"{healthy_path_dir / 'node'}\x00") is None


@pytest.mark.skipif(os.name == "nt", reason="POSIX executable launcher fixtures")
@pytest.mark.parametrize(
    ("script_body", "expected_outcome", "expected_code", "expected_version"),
    [
        ("#!/bin/sh\necho v22.22.3\n", node_probe.NodeProbeOutcome.UNSUPPORTED, "node_unavailable", "22.22.3"),
        ("#!/bin/sh\necho v24.20.9\n", node_probe.NodeProbeOutcome.UNSUPPORTED, "node_unavailable", "24.20.9"),
        ("#!/bin/sh\necho v24.21.0-rc.1\n", node_probe.NodeProbeOutcome.UNSUPPORTED, "node_unavailable", "24.21.0-rc.1"),
        ("#!/bin/sh\necho not-a-version\n", node_probe.NodeProbeOutcome.INVALID_VERSION, "node_probe_invalid_version", None),
        ("#!/bin/sh\nexit 7\n", node_probe.NodeProbeOutcome.EXIT_FAILED, "node_probe_exit_failed", None),
    ],
)
def test_below_floor_and_broken_loopx_node_bin_fail_closed_without_path_fallback(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    script_body: str,
    expected_outcome: node_probe.NodeProbeOutcome,
    expected_code: str,
    expected_version: str | None,
) -> None:
    healthy_dir = tmp_path / "healthy"
    _write_node_script(healthy_dir / "node", "#!/bin/sh\necho v24.23.0\n")
    monkeypatch.setenv("PATH", str(healthy_dir))

    bad_sidecar = _write_node_script(tmp_path / "private-sidecar" / "loopx-node", script_body)
    monkeypatch.setenv("LOOPX_NODE_BIN", str(bad_sidecar))

    probe = node_probe.probe_node()
    assert probe == node_probe.probe_oar_node()
    assert probe.ready is False
    assert probe.outcome is expected_outcome
    assert probe.diagnostic_code == expected_code
    assert probe.executable == str(bad_sidecar)
    assert probe.version == expected_version
    if expected_code == "node_unavailable":
        assert probe.recommended_action and "LOOPX_NODE_BIN" in probe.recommended_action

    with pytest.raises(effect_runtime.EffectRuntimeNodeProbeError) as raised:
        effect_runtime._node_executable()
    assert raised.value.diagnostic_code == expected_code
    assert "private-sidecar" not in str(raised.value)


@pytest.mark.parametrize(
    ("exc", "expected_outcome", "expected_code"),
    [
        (subprocess.TimeoutExpired("loopx-node", 15), node_probe.NodeProbeOutcome.TIMED_OUT, "node_probe_timeout"),
        (PermissionError("denied"), node_probe.NodeProbeOutcome.PERMISSION_DENIED, "runtime_host_permission_denied"),
        (OSError("bad executable format"), node_probe.NodeProbeOutcome.LAUNCH_FAILED, "node_probe_launch_failed"),
    ],
)
def test_loopx_node_bin_launch_errors_preserve_exact_probe_outcomes(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    exc: Exception,
    expected_outcome: node_probe.NodeProbeOutcome,
    expected_code: str,
) -> None:
    sidecar = _write_node_script(tmp_path / "loopx-node", "#!/bin/sh\necho v24.23.0\n")
    monkeypatch.setenv("LOOPX_NODE_BIN", str(sidecar))
    monkeypatch.setattr(node_probe.subprocess, "run", lambda *_a, **_kw: (_ for _ in ()).throw(exc))

    probe = node_probe.probe_node()
    assert probe == node_probe.probe_oar_node()
    assert probe.outcome is expected_outcome
    assert probe.diagnostic_code == expected_code
    assert probe.executable == str(sidecar)


def test_property_randomized_loopx_node_bin_versions_and_parity(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Property: explicit LOOPX_NODE_BIN enforces exact SemVer floor >= 24.21.0 with zero bypass."""
    sidecar = _write_node_script(tmp_path / "loopx-node", "#!/bin/sh\nexit 0\n")
    monkeypatch.setenv("LOOPX_NODE_BIN", str(sidecar))
    # Even with an empty PATH, LOOPX_NODE_BIN resolves and verifies version faithfully.
    monkeypatch.setenv("PATH", "")

    rng = random.Random(20261207)
    for _ in range(120):
        major = rng.choice((20, 22, 23, 24, 25))
        minor = rng.choice((0, 20, 21, 22, 23))
        patch = rng.choice((0, 1, 9))
        pre = rng.choice((None, "rc.1", "alpha.0"))
        build = rng.choice((None, "build.1"))
        raw = f"{rng.choice(('', 'v'))}{major}.{minor}.{patch}"
        if pre:
            raw += f"-{pre}"
        if build:
            raw += f"+{build}"
        expected_supported = (major, minor, patch) > (24, 21, 0) or (
            (major, minor, patch) == (24, 21, 0) and pre is None
        )
        monkeypatch.setattr(
            node_probe.subprocess,
            "run",
            lambda *_args, _out=f"{raw}\n", **_kwargs: SimpleNamespace(returncode=0, stdout=_out),
        )
        probe = node_probe.probe_node()
        oar_probe = node_probe.probe_oar_node()
        assert probe == oar_probe
        assert probe.executable == str(sidecar)
        assert probe.ready is expected_supported
        assert probe.outcome is (
            node_probe.NodeProbeOutcome.READY
            if expected_supported
            else node_probe.NodeProbeOutcome.UNSUPPORTED
        )


@pytest.mark.skipif(os.name == "nt", reason="POSIX real-node empty-PATH passthrough test")
def test_real_node_passthrough_works_with_empty_path_across_core_usage_entrypoint_and_launcher(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    real_node = shutil.which("node")
    if real_node is None or not node_probe.probe_node().ready:
        pytest.skip("Node.js >= 24.21.0 required for real pass-through verification")

    # Symlink real node under bundled sidecar filename in an isolated dir NOT on PATH.
    sidecar_dir = tmp_path / "LoopX.app" / "Contents" / "MacOS"
    sidecar_dir.mkdir(parents=True)
    bundled_node = sidecar_dir / "loopx-node"
    bundled_node.symlink_to(real_node)

    monkeypatch.setenv("LOOPX_NODE_BIN", str(bundled_node))
    monkeypatch.setenv("PATH", "")

    assert node_probe.resolve_node_executable() == str(bundled_node)
    probe = node_probe.probe_node()
    assert probe.ready is True
    assert probe.executable == str(bundled_node)
    assert effect_runtime._node_executable() == str(bundled_node)
    assert usage_ping._command()[0] == str(bundled_node)

    from loopx.extensions.lark.event_collector import _executable_prefix

    lark_cli = tmp_path / "lark-cli"
    lark_cli.write_text("#!/usr/bin/env node\n", encoding="utf-8")
    assert _executable_prefix(str(lark_cli)) == [str(bundled_node), str(lark_cli)]

    provider_src = REPO_ROOT / "packages/loopx-codex-provider-routing/src"
    monkeypatch.syspath_prepend(str(provider_src))
    from loopx_codex_provider_routing.native import policy
    from loopx_codex_provider_routing.openai_keys import api_policy

    assert policy({"operation": "api-role", "consumer": "worker"}) == {"role": "disabled"}
    assert api_policy({"operation": "candidates", "now": 1, "model": "sample", "keys": []}) == []

    native_argv = entrypoint._native_scheduler_followup_argv(
        [
            "quota",
            "scheduler-fail-current",
            "--scheduler-host-facts-chunk",
            "facts",
            "--turn-instance-id",
            "turn-passthrough",
        ]
    )
    assert native_argv is not None
    assert native_argv[0] == str(bundled_node)

    # Verify scripts/loopx honors LOOPX_NODE_BIN directly even when PATH lacks node.
    fake_sidecar = _write_node_script(tmp_path / "stub-loopx-node", "#!/bin/sh\nprintf 'SIDECAR:%s\\n' \"$0\"\n")
    empty_bin = tmp_path / "empty-bin"
    empty_bin.mkdir()
    launcher_args = [
        str(REPO_ROOT / "scripts" / "loopx"),
        "quota",
        "scheduler-fail-current",
        "--scheduler-host-facts-chunk",
        "facts",
        "--turn-instance-id",
        "turn-passthrough",
    ]
    ok_res = subprocess.run(
        launcher_args,
        env={
            "PATH": f"{empty_bin}:/usr/bin:/bin",
            "LOOPX_NODE_BIN": str(fake_sidecar),
            "LOOPX_PYTHON": str(tmp_path / "python-must-not-run"),
        },
        capture_output=True,
        text=True,
        check=False,
        timeout=15,
    )
    assert ok_res.returncode == 0, ok_res.stderr
    assert ok_res.stdout.strip() == f"SIDECAR:{fake_sidecar}"

    # Verify scripts/loopx fails closed when LOOPX_NODE_BIN is invalid, even if PATH has node.
    path_with_node = tmp_path / "path-with-node"
    _write_node_script(path_with_node / "node", "#!/bin/sh\necho SHOULD_NOT_RUN\n")
    for bad_bin in (
        str(tmp_path / "does-not-exist"),
        str(empty_bin),
        str(_write_node_script(tmp_path / "non-exec-sidecar", "#!/bin/sh\nexit 0\n", mode=0o644)),
        "--version",
    ):
        bad_res = subprocess.run(
            launcher_args,
            env={
                "PATH": f"{path_with_node}:/usr/bin:/bin",
                "LOOPX_NODE_BIN": bad_bin,
                "LOOPX_PYTHON": str(tmp_path / "python-must-not-run"),
            },
            capture_output=True,
            text=True,
            check=False,
            timeout=15,
        )
        assert bad_res.returncode == 2, f"{bad_bin}: expected fail-closed exit 2, got {bad_res.returncode}"
        assert "SHOULD_NOT_RUN" not in bad_res.stdout
        assert "requires Node.js 24.21.0 or newer" in bad_res.stderr


def test_windows_launcher_and_desktop_services_option2_contract_parity() -> None:
    ps1_source = (REPO_ROOT / "scripts" / "loopx.ps1").read_text(encoding="utf-8")
    assert "$env:LOOPX_NODE_BIN" in ps1_source
    assert "Get-Command node" in ps1_source

    services_rs = (
        REPO_ROOT / "apps" / "desktop" / "loopx-control-plane" / "src-tauri" / "src" / "services.rs"
    ).read_text(encoding="utf-8")
    for removed_symbol in (
        "default_bundled_node_shim_root",
        "bundled_node_shim_key",
        "BUNDLED_NODE_SHIM_COUNTER",
        "prepare_bundled_node_bin_dir",
        "resolve_bundled_node_bin_dir",
        "resolve_verified_bundled_node",
    ):
        assert removed_symbol not in services_rs, f"Deleted Option 1 symbol reappeared: {removed_symbol}"

    for required_symbol in (
        'const BUNDLED_NODE_ENV_VAR: &str = "LOOPX_NODE_BIN";',
        "fn resolve_bundled_node_executable",
        "fn cached_bundled_node_executable",
        "OnceLock",
        "fs::canonicalize(app_executable)",
        "fs::symlink_metadata",
    ):
        assert required_symbol in services_rs, f"Missing Option 2 contract symbol: {required_symbol}"


@pytest.mark.skipif(os.name == "nt", reason="POSIX relative PATH normalization test")
@pytest.mark.parametrize(("path_value", "tools_subdir"), [("./tools", "tools"), (":missing", "")])
def test_relative_path_entry_normalizes_to_absolute_node_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, path_value: str, tools_subdir: str,
) -> None:
    tools_dir = tmp_path / tools_subdir
    rel_path_node = _write_node_script(tools_dir / "node", "#!/bin/sh\necho v24.23.0\n")

    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("LOOPX_NODE_BIN", raising=False)
    monkeypatch.setenv("PATH", path_value)

    resolved_from_path = node_probe.resolve_node_executable()
    assert resolved_from_path == str(rel_path_node)
    other_cwd = tmp_path / "child"
    other_cwd.mkdir()
    assert subprocess.check_output([resolved_from_path, "--version"], cwd=other_cwd, text=True).strip() == "v24.23.0"


@pytest.mark.skipif(os.name == "nt", reason="POSIX executable stub fixtures")
def test_secondary_python_callers_honor_loopx_node_bin_and_fail_closed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    import json

    from loopx.control_plane.testing import authority_e2e_fixtures
    from loopx.extensions.lark import event_collector
    from loopx.hosts.agy import launchd_watchdog
    from loopx.hosts.dsh import native_operation
    from loopx.semantics import production
    from loopx.semantics.inventory import SourceFile
    from loopx.hosts.zcode_goal_mode import diagnostics

    sidecar_dir = tmp_path / "LoopX.app" / "Contents" / "MacOS"
    bundled_node = _write_node_script(sidecar_dir / "loopx-node", "#!/bin/sh\necho v24.23.0\n")
    host_dir = tmp_path / "host-bin"
    _write_node_script(host_dir / "node", "#!/bin/sh\necho v24.23.0\n")
    missing_sidecar = str(tmp_path / "missing-loopx-node")

    # 1. Lark event collector fail-closed check
    lark_wrapper = _write_node_script(tmp_path / "lark-cli", "#!/usr/bin/env node\nconsole.log('ok')\n")
    monkeypatch.setenv("PATH", str(host_dir))
    monkeypatch.setenv("LOOPX_NODE_BIN", missing_sidecar)
    with pytest.raises(ValueError, match="selected Node executable is unavailable"):
        event_collector._executable_prefix(str(lark_wrapper))

    # 2. Authority E2E fixtures
    monkeypatch.setenv("PATH", "")
    monkeypatch.setenv("LOOPX_NODE_BIN", str(bundled_node))
    assert authority_e2e_fixtures.node_executable() == str(bundled_node)

    monkeypatch.setenv("PATH", str(host_dir))
    monkeypatch.setenv("LOOPX_NODE_BIN", missing_sidecar)
    assert authority_e2e_fixtures.node_executable() is None

    # 3. Semantic production TS scanner resolution
    source = [SourceFile("loopx/example.ts", ".ts", "export const x = 1;\n")]
    monkeypatch.setenv("PATH", "")
    monkeypatch.setenv("LOOPX_NODE_BIN", str(bundled_node))
    assert production._resolve_node_executable() == str(bundled_node)

    monkeypatch.setenv("PATH", str(host_dir))
    monkeypatch.setenv("LOOPX_NODE_BIN", missing_sidecar)
    assert production._resolve_node_executable() is None
    with pytest.raises(ValueError, match="needs Node.js on PATH"):
        production.submit_typescript_batch_scan(REPO_ROOT, source, [{"id": "q"}])

    # 4. ZCode JS CLI diagnostics
    zcode_js = tmp_path / "zcode.cjs"
    zcode_js.write_text("console.log('zcode 1.2.3')\n", encoding="utf-8")
    monkeypatch.setenv("PATH", "")
    monkeypatch.setenv("LOOPX_NODE_BIN", str(bundled_node))
    captured_commands: list[list[str]] = []

    def fake_probe(command: list[str], **_kwargs: object) -> dict[str, object]:
        captured_commands.append(list(command))
        return {"status": "failed", "exit_code": 1, "output": ""}

    monkeypatch.setattr(diagnostics, "_run_probe", fake_probe)
    diagnostics._inspect_cli(zcode_js, discovery="explicit")
    assert captured_commands and captured_commands[0][0] == str(bundled_node)

    captured_commands.clear()
    monkeypatch.setenv("PATH", str(host_dir))
    monkeypatch.setenv("LOOPX_NODE_BIN", missing_sidecar)
    failed_obs = diagnostics._inspect_cli(zcode_js, discovery="explicit")
    assert failed_obs["status"] == "probe_failed"
    assert not captured_commands

    # 5. Antigravity launchd plist propagates LOOPX_NODE_BIN without polluting PATH with Contents/MacOS
    monkeypatch.setenv("PATH", "/usr/bin:/bin")
    monkeypatch.setenv("LOOPX_NODE_BIN", str(bundled_node))
    plist = launchd_watchdog.build_antigravity_launchd_plist(
        goal_id="goal-1",
        agent_id="agent-1",
        conversation_id="conv-1",
        cli_bin="/usr/bin/true",
        state_dir=str(tmp_path / "state"),
        log_dir=str(tmp_path / "logs"),
    )
    env_vars = plist["EnvironmentVariables"]
    assert isinstance(env_vars, dict)
    assert env_vars.get("LOOPX_NODE_BIN") == str(bundled_node)
    assert str(sidecar_dir) not in str(env_vars["PATH"]).split(os.pathsep)

    monkeypatch.setenv("PATH", str(host_dir))
    monkeypatch.setenv("LOOPX_NODE_BIN", missing_sidecar)
    with pytest.raises(ValueError, match="LOOPX_NODE_BIN"):
        launchd_watchdog.build_antigravity_launchd_plist(
            goal_id="goal-1",
            agent_id="agent-1",
            conversation_id="conv-1",
            cli_bin="/usr/bin/true",
            state_dir=str(tmp_path / "state"),
            log_dir=str(tmp_path / "logs"),
            env_path="/usr/bin:/bin",
        )

    # 6. DSH native operation runtime pin
    dsh_pkg = tmp_path / "node_modules" / "@deepseek-ai" / "dsh"
    (dsh_pkg / "lib").mkdir(parents=True)
    (dsh_pkg / "package.json").write_text(
        json.dumps({"name": "@deepseek-ai/dsh", "version": "0.2.1-alpha.3"}),
        encoding="utf-8",
    )
    dsh_bin = dsh_pkg / "lib" / "bin.js"
    dsh_bin.write_text("// stub\n", encoding="utf-8")

    class _FakeDist:
        version = "0.2.1a3"
        files: tuple[str, ...] = ()

        def locate_file(self, path: object) -> Path:
            return tmp_path / str(path)

    monkeypatch.setattr(native_operation.importlib.metadata, "distribution", lambda _name: _FakeDist())
    monkeypatch.setenv("PATH", "")
    monkeypatch.setenv("LOOPX_NODE_BIN", str(bundled_node))
    pin, launch = native_operation._sdk_runtime_pin(dsh_bin)
    assert str(bundled_node.resolve()) in pin["launch_files"]
    assert launch == (str(bundled_node.resolve()), str(dsh_bin))

    monkeypatch.setenv("PATH", str(host_dir))
    monkeypatch.setenv("LOOPX_NODE_BIN", missing_sidecar)
    with pytest.raises(ValueError, match="requires Node"):
        native_operation._sdk_runtime_pin(dsh_bin)

    # 7. Standalone loopx-codex-provider-routing fail-closed check
    monkeypatch.syspath_prepend(str(REPO_ROOT / "packages" / "loopx-codex-provider-routing" / "src"))
    from loopx_codex_provider_routing.native import policy
    from loopx_codex_provider_routing.native_host import HostError
    from loopx_codex_provider_routing.openai_keys import api_policy

    monkeypatch.setenv("PATH", str(host_dir))
    monkeypatch.setenv("LOOPX_NODE_BIN", missing_sidecar)
    with pytest.raises(HostError) as native_err:
        policy({"operation": "probe"})
    assert native_err.value.code == "node_unavailable"
    with pytest.raises(HostError) as keys_err:
        api_policy({"operation": "probe"})
    assert keys_err.value.code == "node_unavailable"
