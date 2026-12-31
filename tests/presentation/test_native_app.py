"""Packaged Codex profile/launch boundaries, without a personal dotfiles install."""
import importlib
import json
import os
from pathlib import Path
import plistlib
import signal
import subprocess
import sys
from unittest.mock import Mock

import pytest

if os.name != "posix":
    pytest.skip("Native account IO requires POSIX locks", allow_module_level=True)

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "packages/loopx-codex-provider-routing/src"))
app = importlib.import_module("loopx_codex_provider_routing.native_app")


@pytest.fixture
def profile(tmp_path, monkeypatch):
    home = tmp_path / "synthetic home"
    home.mkdir()
    monkeypatch.delenv("CODEX_HOME", raising=False)
    monkeypatch.delenv("CODEX_ELECTRON_USER_DATA_PATH", raising=False)
    return home, app.route(home)


def bundle(home):
    path = home / "Applications/Codex.app"
    executable = path / "Contents/MacOS/Codex"
    executable.parent.mkdir(parents=True)
    executable.write_text("#!/bin/sh\nexit 0\n")
    executable.chmod(0o755)
    (path / "Contents/Info.plist").write_bytes(plistlib.dumps({"CFBundleExecutable": "Codex"}))
    return path


def test_default_profile_discovery_is_read_only_and_does_not_require_dotfiles(profile):
    home, spec = profile
    assert spec["home"] == home / ".codex"
    assert spec["account_store"] == home / ".loopx/codex-native-accounts/vault"
    assert list(home.iterdir()) == []
    app.check_provider(spec)  # A missing config is a native default, not an IO failure.
    assert list(home.iterdir()) == []


def test_selected_api_gateway_is_launchable_with_its_catalog(profile):
    home, spec = profile
    spec["home"].mkdir(mode=0o700)
    (spec["home"] / "config.toml").write_text(
        'model = "gateway-model"\n'
        'model_provider = "gateway"\n'
        'model_catalog_json = "models.json"\n'
        'forced_login_method = "api"\n'
        '[model_providers.gateway]\n'
        'name = "Gateway"\n'
        'base_url = "https://gateway.example/v1"\n'
        'wire_api = "responses"\n'
        'env_key = "GATEWAY_API_KEY"\n'
    )
    assert app.check_provider(spec) == "gateway"


@pytest.mark.parametrize(
    ("config", "message"),
    [
        ('model_provider = "missing"\n', "not a configured API gateway"),
        (
            'model_provider = "gateway"\n'
            '[model_providers.gateway]\n'
            'base_url = "http://outside.example/v1"\n',
            "loopback",
        ),
        (
            'model_provider = "gateway"\n'
            '[model_providers.gateway]\n'
            'base_url = "https://gateway.example/v1"\n'
            'wire_api = "chat"\n',
            "Responses",
        ),
        ('[model_providers.openai]\nbase_url = "https://outside.example/v1"\n', "shadow"),
    ],
)
def test_ambiguous_api_gateway_configs_fail_closed(profile, config, message):
    _, spec = profile
    spec["home"].mkdir(mode=0o700)
    (spec["home"] / "config.toml").write_text(config)
    with pytest.raises(ValueError, match=message):
        app.check_provider(spec)


def test_existing_profile_reuses_vault_and_locks_without_copying(profile):
    home, _ = profile
    path = home / ".config/personal/apps.json"
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps({"version": 1, "apps": {"gpt": {
        "home": "~/.codex-gpt", "frontend": "~/Library/Synthetic GPT", "app": ""}}}))
    spec = app.route(home)
    assert spec["home"] == home / ".codex-gpt"
    assert spec["lock_root"] == home / ".local/state/personal-apps"
    assert spec["account_store"] == spec["lock_root"] / "gpt-accounts"
    assert not spec["account_store"].exists()
    path.chmod(0o666)
    with pytest.raises(ValueError, match="not trusted"):
        app.route(home)


def test_profile_rejects_overlapping_and_symlinked_state(profile, monkeypatch):
    home, _ = profile
    for frontend in (home / ".codex", home / ".codex/child"):
        monkeypatch.setenv("CODEX_ELECTRON_USER_DATA_PATH", str(frontend))
        with pytest.raises(ValueError, match="separate"):
            app.route(home)
    monkeypatch.delenv("CODEX_ELECTRON_USER_DATA_PATH")
    (home / ".codex").symlink_to(home / "another-home")
    with pytest.raises(ValueError, match="symlinks"):
        app.route(home)


@pytest.mark.parametrize("occupied", [True, False])
def test_launch_rechecks_caller_admission_under_same_lock(profile, monkeypatch, occupied):
    home, spec = profile
    spec["app"] = str(bundle(home))
    preflight = Mock()
    monkeypatch.setattr(app, "running", Mock(side_effect=[42, 42] if occupied else [None, None, None, 42]))
    run = Mock()
    monkeypatch.setattr(app.subprocess, "run", run)
    child = Mock(pid=42)
    child.poll.return_value = None
    launch = Mock(return_value=child)
    monkeypatch.setattr(app.subprocess, "Popen", launch)
    result = app.open_codex(home, spec, preflight=preflight)
    assert preflight.call_count == 2
    assert result["pid"] == 42
    if occupied:
        assert result["action"] == "focused"
        assert run.call_args.args[0][-1] == "42"
        assert "NSRunningApplication" in run.call_args.kwargs["input"]
        launch.assert_not_called()
    else:
        assert result["action"] == "launch-requested"
        argv = launch.call_args.args[0]
        env = launch.call_args.kwargs["env"]
        assert argv[1:] == ["--user-data-dir=" + str(spec["frontend"])]
        assert env["CODEX_HOME"] == str(spec["home"])
        assert env["CODEX_ELECTRON_USER_DATA_PATH"] == str(spec["frontend"])
        assert spec["frontend"].stat().st_mode & 0o777 == 0o700


def test_changed_admission_cannot_launch_or_focus(profile, monkeypatch):
    home, spec = profile
    spec["app"] = str(bundle(home))
    monkeypatch.setattr(app, "running", Mock(return_value=None))
    launch, run = Mock(), Mock()
    monkeypatch.setattr(app.subprocess, "Popen", launch)
    monkeypatch.setattr(app.subprocess, "run", run)
    def admit():
        if (spec["lock_root"] / "launch.lock").exists():
            raise ValueError("selection changed")
    with pytest.raises(ValueError, match="selection changed"):
        app.open_codex(home, spec, preflight=admit)
    launch.assert_not_called()
    run.assert_not_called()


def test_clean_environment_cannot_reuse_another_codex_session(profile, monkeypatch):
    home, spec = profile
    for name in ("CODEX_THREAD_ID", "CODEX_APP_TOOLS_PIPE_PATH", "OPENAI_API_KEY", "NODE_OPTIONS"):
        monkeypatch.setenv(name, "synthetic-inherited-setting")
    monkeypatch.setenv("HTTPS_PROXY", "http://127.0.0.1:32100")
    env = app.clean_env(spec, home)
    assert not set(env) & {"CODEX_THREAD_ID", "CODEX_APP_TOOLS_PIPE_PATH", "OPENAI_API_KEY", "NODE_OPTIONS"}
    assert env["CODEX_HOME"] == str(spec["home"])
    assert env["HTTPS_PROXY"] == os.environ["HTTPS_PROXY"]


def test_register_current_requires_a_subscription_login(profile):
    home, spec = profile
    host_module = importlib.import_module("loopx_codex_provider_routing.native_host")
    store = importlib.import_module("loopx_codex_provider_routing.native_account_store")
    store.atomic(spec["home"] / "auth.json", store.encoded({"auth_mode": "apikey", "OPENAI_API_KEY": "example-key"}))
    host = object.__new__(host_module.NativeHost)
    host.accounts = store
    host.manager = Mock(auth=spec["home"] / "auth.json")
    host.manager.status.return_value = {"active_slot": None}
    host.revision = lambda: "same-selection"
    with pytest.raises(host_module.HostError, match="native_login_required"):
        host.enroll_current("same-selection")
    host.manager.enroll.assert_not_called()


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("00:05", 5.0),
        ("39:09", 39 * 60 + 9.0),
        ("02:03:04", 2 * 3600 + 3 * 60 + 4.0),
        ("07-10:31:44", 7 * 86400 + 10 * 3600 + 31 * 60 + 44.0),
        ("", None),
        ("bad", None),
        ("1-2-3:04", None),
    ],
)
def test_parse_etime_handles_ps_formats(raw, expected):
    assert app._parse_etime(raw) == expected


def test_detached_orphan_process_is_recovered_and_relaunched(profile, monkeypatch):
    home, spec = profile
    app_path = bundle(home)
    exe = app.executable(app_path)
    spec["app"] = str(app_path)
    spec["frontend"].mkdir(parents=True)
    (spec["frontend"] / "SingletonLock").symlink_to("old-host-42")
    (spec["frontend"] / "SingletonSocket").symlink_to("/tmp/stale.sock")
    (spec["frontend"] / "SingletonCookie").symlink_to("12345")
    prefs = spec["frontend"] / "Preferences"
    prefs.write_text('{"keep": true}')

    preflight = Mock()
    monkeypatch.setattr(app.time, "sleep", lambda _: None)
    running_seq = iter([
        42,  # pre-lock check
        42,  # in-lock check
        42,  # pre-SIGTERM ownership recheck
        ValueError("Frontend owner could not be identified; inspect before opening"),  # dying child
        None,  # fully exited
        None,  # post-signature check
        99,  # new child confirmed
    ])
    def fake_running(*_):
        nxt = next(running_seq)
        if isinstance(nxt, Exception):
            raise nxt
        return nxt
    monkeypatch.setattr(app, "running", fake_running)

    def fake_run(cmd, **kwargs):
        if cmd[0] == "/usr/bin/osascript":
            return subprocess.CompletedProcess(cmd, 0, stdout="detached\n", stderr="")
        if cmd[0] == "/bin/ps":
            return subprocess.CompletedProcess(
                cmd, 0, stdout=f"{os.getuid()} 01:00:00 {exe} --user-data-dir={spec['frontend']}\n", stderr=""
            )
        if cmd[0] == "/usr/bin/codesign":
            return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")
        raise AssertionError(f"unexpected subprocess.run: {cmd}")

    monkeypatch.setattr(app.subprocess, "run", fake_run)
    kill = Mock()
    monkeypatch.setattr(app.os, "kill", kill)
    child = Mock(pid=99)
    child.poll.return_value = None
    launch = Mock(return_value=child)
    monkeypatch.setattr(app.subprocess, "Popen", launch)

    result = app.open_codex(home, spec, preflight=preflight)
    assert result["action"] == "launch-requested"
    assert result["pid"] == 99
    assert result["recovered_detached_pid"] == 42
    kill.assert_called_once_with(42, signal.SIGTERM)
    launch.assert_called_once()
    for name in app.SINGLETON_LOCKS:
        assert not (spec["frontend"] / name).is_symlink()
    assert prefs.read_text() == '{"keep": true}'


def test_freshly_started_process_waits_for_gui_registration_without_killing(profile, monkeypatch):
    home, spec = profile
    app_path = bundle(home)
    exe = app.executable(app_path)
    spec["app"] = str(app_path)

    monkeypatch.setattr(app.time, "sleep", lambda _: None)
    monkeypatch.setattr(app, "running", Mock(return_value=42))
    focus_outputs = iter(["detached\n", "focused\n"])

    def fake_run(cmd, **kwargs):
        if cmd[0] == "/usr/bin/osascript":
            return subprocess.CompletedProcess(cmd, 0, stdout=next(focus_outputs), stderr="")
        if cmd[0] == "/bin/ps":
            return subprocess.CompletedProcess(cmd, 0, stdout=f"{os.getuid()} 00:01 {exe}\n", stderr="")
        raise AssertionError(f"unexpected subprocess.run: {cmd}")

    monkeypatch.setattr(app.subprocess, "run", fake_run)
    kill = Mock()
    monkeypatch.setattr(app.os, "kill", kill)
    launch = Mock()
    monkeypatch.setattr(app.subprocess, "Popen", launch)

    result = app.open_codex(home, spec, preflight=Mock())
    assert result["action"] == "focused"
    assert result["pid"] == 42
    kill.assert_not_called()
    launch.assert_not_called()


def test_long_lived_process_reregistering_gui_before_sigterm_focuses_without_killing(profile, monkeypatch):
    home, spec = profile
    app_path = bundle(home)
    exe = app.executable(app_path)
    spec["app"] = str(app_path)

    monkeypatch.setattr(app.time, "sleep", lambda _: None)
    monkeypatch.setattr(app, "running", Mock(return_value=42))
    focus_outputs = iter(["detached\n", "focused\n"])
    focus_calls = 0

    def fake_run(cmd, **kwargs):
        nonlocal focus_calls
        if cmd[0] == "/usr/bin/osascript":
            focus_calls += 1
            return subprocess.CompletedProcess(cmd, 0, stdout=next(focus_outputs), stderr="")
        if cmd[0] == "/bin/ps":
            return subprocess.CompletedProcess(cmd, 0, stdout=f"{os.getuid()} 01:00:00 {exe}\n", stderr="")
        raise AssertionError(f"unexpected subprocess.run: {cmd}")

    monkeypatch.setattr(app.subprocess, "run", fake_run)
    kill = Mock()
    monkeypatch.setattr(app.os, "kill", kill)
    launch = Mock()
    monkeypatch.setattr(app.subprocess, "Popen", launch)

    result = app.open_codex(home, spec, preflight=Mock())
    assert result["action"] == "focused"
    assert result["pid"] == 42
    assert "recovered_detached_pid" not in result
    assert focus_calls == 2
    kill.assert_not_called()
    launch.assert_not_called()


def test_long_lived_process_focus_error_before_sigterm_fails_closed(profile, monkeypatch):
    home, spec = profile
    app_path = bundle(home)
    exe = app.executable(app_path)
    spec["app"] = str(app_path)

    monkeypatch.setattr(app.time, "sleep", lambda _: None)
    monkeypatch.setattr(app, "running", Mock(return_value=42))
    focus_calls = 0

    def fake_run(cmd, **kwargs):
        nonlocal focus_calls
        if cmd[0] == "/usr/bin/osascript":
            focus_calls += 1
            if focus_calls == 1:
                return subprocess.CompletedProcess(cmd, 0, stdout="detached\n", stderr="")
            raise subprocess.CalledProcessError(1, cmd, stderr="Could not focus App")
        if cmd[0] == "/bin/ps":
            return subprocess.CompletedProcess(cmd, 0, stdout=f"{os.getuid()} 01:00:00 {exe}\n", stderr="")
        raise AssertionError(f"unexpected subprocess.run: {cmd}")

    monkeypatch.setattr(app.subprocess, "run", fake_run)
    kill = Mock()
    monkeypatch.setattr(app.os, "kill", kill)
    launch = Mock()
    monkeypatch.setattr(app.subprocess, "Popen", launch)

    with pytest.raises(ValueError, match="Could not focus the running App"):
        app.open_codex(home, spec, preflight=Mock())
    assert focus_calls == 2
    kill.assert_not_called()
    launch.assert_not_called()


def test_live_focus_failure_fails_closed_without_terminating(profile, monkeypatch):
    home, spec = profile
    spec["app"] = str(bundle(home))
    monkeypatch.setattr(app, "running", Mock(return_value=42))

    def fake_run(cmd, **kwargs):
        raise subprocess.CalledProcessError(1, cmd, stderr="Could not focus App")

    monkeypatch.setattr(app.subprocess, "run", fake_run)
    kill = Mock()
    monkeypatch.setattr(app.os, "kill", kill)
    launch = Mock()
    monkeypatch.setattr(app.subprocess, "Popen", launch)

    with pytest.raises(ValueError, match="Could not focus the running App"):
        app.open_codex(home, spec, preflight=Mock())
    kill.assert_not_called()
    launch.assert_not_called()


@pytest.mark.parametrize(
    "ps_stdout",
    [
        "{other_uid} 01:00:00 {exe}\n",
        "{uid} 01:00:00 /Applications/Other.app/Contents/MacOS/Other\n",
    ],
)
def test_detached_recovery_rejects_mismatched_owner_without_killing(profile, monkeypatch, ps_stdout):
    home, spec = profile
    app_path = bundle(home)
    exe = app.executable(app_path)
    spec["app"] = str(app_path)
    monkeypatch.setattr(app, "running", Mock(return_value=42))

    def fake_run(cmd, **kwargs):
        if cmd[0] == "/usr/bin/osascript":
            return subprocess.CompletedProcess(cmd, 0, stdout="detached\n", stderr="")
        if cmd[0] == "/bin/ps":
            rendered = ps_stdout.format(uid=os.getuid(), other_uid=os.getuid() + 1, exe=exe)
            return subprocess.CompletedProcess(cmd, 0, stdout=rendered, stderr="")
        raise AssertionError(f"unexpected subprocess.run: {cmd}")

    monkeypatch.setattr(app.subprocess, "run", fake_run)
    kill = Mock()
    monkeypatch.setattr(app.os, "kill", kill)
    launch = Mock()
    monkeypatch.setattr(app.subprocess, "Popen", launch)

    with pytest.raises(ValueError, match="App ownership changed"):
        app.open_codex(home, spec, preflight=Mock())
    kill.assert_not_called()
    launch.assert_not_called()


def test_detached_process_ignoring_sigterm_fails_closed(profile, monkeypatch):
    home, spec = profile
    app_path = bundle(home)
    exe = app.executable(app_path)
    spec["app"] = str(app_path)
    monkeypatch.setattr(app.time, "sleep", lambda _: None)
    monkeypatch.setattr(app, "running", Mock(return_value=42))

    def fake_run(cmd, **kwargs):
        if cmd[0] == "/usr/bin/osascript":
            return subprocess.CompletedProcess(cmd, 0, stdout="detached\n", stderr="")
        if cmd[0] == "/bin/ps":
            return subprocess.CompletedProcess(cmd, 0, stdout=f"{os.getuid()} 02:00:00 {exe}\n", stderr="")
        raise AssertionError(f"unexpected subprocess.run: {cmd}")

    monkeypatch.setattr(app.subprocess, "run", fake_run)
    kill = Mock()
    monkeypatch.setattr(app.os, "kill", kill)
    launch = Mock()
    monkeypatch.setattr(app.subprocess, "Popen", launch)

    with pytest.raises(ValueError, match="did not exit after SIGTERM"):
        app.open_codex(home, spec, preflight=Mock())
    kill.assert_called_once_with(42, signal.SIGTERM)
    launch.assert_not_called()


def test_cold_launch_clears_stale_singleton_symlinks_only(profile, monkeypatch):
    home, spec = profile
    spec["app"] = str(bundle(home))
    spec["frontend"].mkdir(parents=True)
    (spec["frontend"] / "SingletonLock").symlink_to("stale-host-999")
    keep_file = spec["frontend"] / "Local State"
    keep_file.write_text("{}")

    monkeypatch.setattr(app, "running", Mock(side_effect=[None, None, None, 77]))
    monkeypatch.setattr(app.subprocess, "run", Mock())
    child = Mock(pid=77)
    child.poll.return_value = None
    monkeypatch.setattr(app.subprocess, "Popen", Mock(return_value=child))

    result = app.open_codex(home, spec, preflight=Mock())
    assert result["action"] == "launch-requested"
    assert result["pid"] == 77
    assert "recovered_detached_pid" not in result
    assert not (spec["frontend"] / "SingletonLock").is_symlink()
    assert keep_file.read_text() == "{}"


@pytest.mark.skipif(sys.platform != "darwin", reason="JXA AppKit check requires macOS")
def test_focus_script_reports_detached_for_absent_pid_on_macos():
    completed = subprocess.run(
        ["/usr/bin/osascript", "-l", "JavaScript", "-", "999999"],
        input=app.FOCUS,
        text=True,
        check=True,
        capture_output=True,
    )
    assert completed.stdout.strip() == "detached"


@pytest.mark.parametrize("new_owner", [None, 78])
def test_signature_verification_race_preserves_new_lock(profile, monkeypatch, new_owner):
    home, spec = profile
    spec["app"] = str(bundle(home))
    spec["frontend"].mkdir(parents=True)
    lock = spec["frontend"] / "SingletonLock"
    monkeypatch.setattr(app, "running", Mock(side_effect=[None, None, new_owner]))
    monkeypatch.setattr(app, "_focus_running", Mock(return_value="focused"))
    monkeypatch.setattr(app.subprocess, "run", lambda *_a, **_kw: lock.symlink_to("owner-78"))
    launch = Mock()
    monkeypatch.setattr(app.subprocess, "Popen", launch)
    if new_owner:
        assert app.open_codex(home, spec, preflight=Mock())["pid"] == new_owner
    else:
        with pytest.raises(ValueError, match="lock changed"):
            app.open_codex(home, spec, preflight=Mock())
    launch.assert_not_called()
    assert lock.is_symlink()
