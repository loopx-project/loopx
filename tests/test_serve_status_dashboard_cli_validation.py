from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from loopx import dashboard_launcher
from loopx.cli import main
from loopx.cli_commands import support_control

REPO_ROOT = Path(__file__).resolve().parents[1]


def _isolated_env(home: Path) -> dict[str, str]:
    env = dict(os.environ)
    env["HOME"] = str(home)
    env["USERPROFILE"] = str(home)
    env.pop("HOMEDRIVE", None)
    env.pop("HOMEPATH", None)
    env["PYTHONPATH"] = str(REPO_ROOT)
    return env


def _run_module(
    module: str,
    args: list[str],
    *,
    cwd: Path,
    env: dict[str, str] | None = None,
    timeout: float = 10.0,
) -> subprocess.CompletedProcess[str]:
    run_env = dict(os.environ) if env is None else dict(env)
    run_env.setdefault("PYTHONPATH", str(REPO_ROOT))
    return subprocess.run(
        [sys.executable, "-m", module, *args],
        cwd=str(cwd),
        env=run_env,
        capture_output=True,
        text=True,
        timeout=timeout,
        check=False,
    )


@pytest.mark.parametrize("module", ["loopx.cli", "loopx.entrypoint"])
def test_serve_status_rejects_invalid_flags_before_binding(
    tmp_path: Path, module: str
) -> None:
    reg = tmp_path / "reg.json"
    reg.write_text('{"schema_version":"loopx_registry_v0","goals":[]}', encoding="utf-8")
    base = ["--registry", str(reg), "--format", "json", "serve-status"]

    cases = [
        (["--host", "   "], "requires a loopback --host"),
        (["--host", "example.com"], "requires a loopback --host"),
        (["--port", "-1"], "--port must be an integer between 0 and 65535"),
        (["--port", "65536"], "--port must be an integer between 0 and 65535"),
        (["--path", "   "], "--path must be a non-empty URL path"),
        (["--path", "/status?x=1"], "--path must be a non-empty URL path"),
        (["--path", "/status#frag"], "--path must be a non-empty URL path"),
        (["--path", "/bad path"], "--path must be a non-empty URL path"),
        (["--limit", "-5"], "--limit must be a non-negative integer"),
        (["--scan-root", ""], "--scan-root must be a non-empty path"),
        (["--scan-path", "   "], "--scan-path must be a non-empty path"),
    ]
    for extra, expected in cases:
        completed = _run_module(module, [*base, *extra], cwd=tmp_path, timeout=5.0)
        assert completed.returncode == 1, f"{extra} -> {completed.stderr or completed.stdout}"
        assert "Traceback" not in completed.stderr
        payload = json.loads(completed.stdout)
        assert payload["ok"] is False
        assert expected in payload["error"]

    # Runtime-root blank also fails closed cleanly.
    rt_bad = _run_module(
        module,
        ["--registry", str(reg), "--runtime-root", "   ", "--format", "json", "serve-status"],
        cwd=tmp_path,
        timeout=5.0,
    )
    assert rt_bad.returncode == 1
    assert "--runtime-root must be a non-empty path" in json.loads(rt_bad.stdout)["error"]

    # Markdown error output renders failure cleanly.
    md = _run_module(
        module,
        ["--registry", str(reg), "--format", "markdown", "serve-status", "--path", "   "],
        cwd=tmp_path,
        timeout=5.0,
    )
    assert md.returncode == 1
    assert md.stdout.startswith("# LoopX serve-status could not start")
    assert "--path must be a non-empty URL path" in md.stdout


@pytest.mark.parametrize("module", ["loopx.cli", "loopx.entrypoint"])
def test_dashboard_rejects_invalid_flags_before_probing_or_starting(
    tmp_path: Path, module: str
) -> None:
    reg = tmp_path / "reg.json"
    reg.write_text('{"schema_version":"loopx_registry_v0","goals":[]}', encoding="utf-8")
    regular_file = tmp_path / "not-a-dir"
    regular_file.write_text("x", encoding="utf-8")
    base = ["--registry", str(reg), "--format", "json", "dashboard", "--no-open"]

    cases = [
        (["--host", "   "], "requires a loopback --host"),
        (["--host", "example.com"], "requires a loopback --host"),
        (["--port", "0"], "--port must be an integer between 1 and 65535"),
        (["--port", "-1"], "--port must be an integer between 1 and 65535"),
        (["--port", "70000"], "--port must be an integer between 1 and 65535"),
        (["--limit", "-1"], "--limit must be a non-negative integer"),
        (["--goal-id", "   "], "--goal-id must be a non-empty identifier"),
        (["--goal-id", "../evil"], "path separators or traversal"),
        (["--goal-id", "a/b"], "path separators or traversal"),
        (["--codex-bin", "   "], "--codex-bin must be a non-empty executable"),
        (["--claude-bin", ""], "--claude-bin must be a non-empty executable"),
        (["--kiro-cli-bin", "   "], "--kiro-cli-bin must be a non-empty executable"),
        (["--lark-cli-bin", ""], "--lark-cli-bin must be a non-empty executable"),
        (["--assets-dir", ""], "--assets-dir must be a non-empty path"),
        (["--assets-dir", str(regular_file)], "--assets-dir must be an existing directory"),
        (["--assets-dir", str(tmp_path / "missing-dir")], "--assets-dir must be an existing directory"),
        (["--scan-root", ""], "--scan-root must be a non-empty path"),
        (["--scan-path", "   "], "--scan-path must be a non-empty path"),
    ]
    for extra, expected in cases:
        completed = _run_module(module, [*base, *extra], cwd=tmp_path, timeout=5.0)
        assert completed.returncode == 1, f"{extra} -> {completed.stderr or completed.stdout}"
        assert "Traceback" not in completed.stderr
        payload = json.loads(completed.stdout)
        assert payload["ok"] is False
        assert payload["schema_version"] == "loopx_dashboard_start_v0"
        assert expected in payload["error"]


def test_launch_dashboard_validates_host_and_port_before_probing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    probed: list[tuple[str, int]] = []
    def fake_probe(host: str, port: int, **_kwargs: object) -> str:
        probed.append((host, port))
        return "unavailable"

    monkeypatch.setattr(dashboard_launcher, "_probe_existing_chat", fake_probe)

    with pytest.raises(ValueError, match="requires a loopback --host"):
        dashboard_launcher.launch_dashboard(host="example.com", port=8767, open_browser=False)
    with pytest.raises(ValueError, match="--port must be an integer between 1 and 65535"):
        dashboard_launcher.launch_dashboard(host="127.0.0.1", port=-1, open_browser=False)
    with pytest.raises(ValueError, match="--port must be an integer between 1 and 65535"):
        dashboard_launcher.launch_dashboard(host="127.0.0.1", port=0, open_browser=False)
    assert probed == []


@pytest.mark.skipif(os.name == "nt", reason="POSIX ~user expansion and symlinks")
def test_unresolvable_tilde_user_and_broken_assets_symlink_fail_closed(
    tmp_path: Path,
) -> None:
    reg = tmp_path / "reg.json"
    reg.write_text('{"schema_version":"loopx_registry_v0","goals":[]}', encoding="utf-8")
    broken_assets = tmp_path / "broken-assets"
    broken_assets.symlink_to(tmp_path / "missing-assets")

    tilde_cases = [
        ["--registry", str(reg), "--format", "json", "serve-status", "--scan-root", "~unknown_loopx_user_xyz/s"],
        ["--registry", str(reg), "--format", "json", "serve-status", "--scan-path", "~unknown_loopx_user_xyz/p"],
        ["--registry", str(reg), "--runtime-root", "~unknown_loopx_user_xyz/rt", "--format", "json", "serve-status"],
        ["--registry", str(reg), "--format", "json", "dashboard", "--no-open", "--assets-dir", "~unknown_loopx_user_xyz/a"],
        ["--registry", str(reg), "--format", "json", "dashboard", "--no-open", "--codex-bin", "~unknown_loopx_user_xyz/bin/codex"],
        ["--registry", str(reg), "--format", "json", "dashboard", "--no-open", "--lark-cli-bin", "~unknown_loopx_user_xyz/bin/lark"],
    ]
    for argv in tilde_cases:
        completed = _run_module("loopx.entrypoint", argv, cwd=tmp_path, timeout=5.0)
        assert completed.returncode == 1, f"{argv} -> {completed.stderr or completed.stdout}"
        assert "Traceback" not in completed.stderr
        payload = json.loads(completed.stdout)
        assert payload["ok"] is False
        assert "home directory could not be expanded" in payload["error"]

    broken_res = _run_module(
        "loopx.entrypoint",
        ["--registry", str(reg), "--format", "json", "dashboard", "--no-open", "--assets-dir", str(broken_assets)],
        cwd=tmp_path,
        timeout=5.0,
    )
    assert broken_res.returncode == 1
    assert "--assets-dir must be an existing directory" in json.loads(broken_res.stdout)["error"]


def test_tilde_expansion_and_meaningful_spaces_preserved(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = tmp_path / "isolated-home"
    assets = home / "web bundle "
    scan_dir = home / "scan dir "
    assets.mkdir(parents=True)
    scan_dir.mkdir(parents=True)
    for key, value in _isolated_env(home).items():
        if key in {"HOME", "USERPROFILE"}:
            monkeypatch.setenv(key, value)
    monkeypatch.delenv("HOMEDRIVE", raising=False)
    monkeypatch.delenv("HOMEPATH", raising=False)

    status_calls: list[dict[str, object]] = []
    monkeypatch.setattr(support_control, "serve_status", lambda **kw: status_calls.append(kw))
    assert (
        main(
            [
                "serve-status",
                "--port",
                "0",
                "--limit",
                "0",
                "--scan-root",
                "~/scan dir ",
            ]
        )
        == 0
    )
    assert status_calls[-1]["port"] == 0
    assert status_calls[-1]["limit"] == 0
    assert status_calls[-1]["scan_roots"] == [scan_dir]

    dash_calls: list[dict[str, object]] = []
    def fake_launch(**kw: object) -> int:
        dash_calls.append(kw)
        return 0

    monkeypatch.setattr(support_control, "launch_dashboard", fake_launch)
    assert (
        main(
            [
                "dashboard",
                "--no-open",
                "--goal-id",
                "demo-goal",
                "--assets-dir",
                "~/web bundle ",
                "--codex-bin",
                "~/bin/codex",
                "--scan-path",
                "~/scan dir ",
            ]
        )
        == 0
    )
    assert dash_calls[-1]["goal_id"] == "demo-goal"
    assert dash_calls[-1]["assets_dir"] == assets.resolve()
    assert dash_calls[-1]["codex_bin"] == str(home / "bin" / "codex")
    assert dash_calls[-1]["scan_roots"] == [scan_dir]
