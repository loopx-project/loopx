"""Service alignment preserves the real Chat admission boundary and manager route."""
from __future__ import annotations

from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import plistlib
import shlex
import subprocess
import sys
import socket
from threading import Thread
import time
from types import SimpleNamespace
import urllib.request
import uuid

import pytest

from loopx import runtime_activation as activation
from loopx.hosts import managed_service_runtime as managed_runtime
from loopx.hosts.chat_rollout import receive, request_roll
from loopx.hosts.managed_service_runtime import _retarget, _verify_services, align_managed_runtime
from loopx.chat.store import ChatSessionStore


@pytest.fixture
def managed(tmp_path, monkeypatch):
    if sys.platform == "win32":
        pytest.skip("macOS launchd fixture executes POSIX launchers")
    monkeypatch.setattr("loopx.hosts.managed_service_runtime._verify_services", lambda *_: None)
    monkeypatch.setattr(Path, "home", staticmethod(lambda: tmp_path))
    root = tmp_path / "original data"
    agents = tmp_path / "Library/LaunchAgents"
    agents.mkdir(parents=True)
    target = tmp_path / "new runtime's $literal" / "loopx"
    target.parent.mkdir()
    identity = {"schema_version": "loopx_runtime_identity_v1", "package_version": "2.2.0",
        "release_id": "new", "source_revision": "new-revision"}
    doctor = {"ok": True, "scope": "installation_only", "service_runtime_identity": identity,
        "python": {"executable": sys.executable}}
    target.write_text(f"#!{sys.executable}\nimport json,os,sys\n"
        f"print({json.dumps(json.dumps(doctor))} if 'doctor' in sys.argv else json.dumps({{'args':sys.argv[1:],'home':os.getenv('CODEX_HOME'),'python':os.getenv('LOOPX_PYTHON')}}))\n")
    target.chmod(0o700)
    loaded, calls = {}, []
    for kind in ("status", "chat"):
        label = f"com.loopx.{kind}"
        args = ["/old/bin/loopx", "--registry", str(tmp_path / "registry"),
            "--runtime-root", str(root), "chat" if kind == "chat" else "serve-status",
            "--host", "127.0.0.1", "--port", "8767" if kind == "chat" else "8766"]
        shell = "export CODEX_HOME='/original account'; export LOOPX_PYTHON='/old/python'; exec " + shlex.join(args)
        payload = {"Label": label, "ProgramArguments": ["/bin/sh", "-c", shell],
            "KeepAlive": True, "ThrottleInterval": 10, "StandardErrorPath": str(tmp_path / f"{kind}.err")}
        (agents / f"{label}.plist").write_bytes(plistlib.dumps(payload))
        loaded[label] = payload
    original_run = subprocess.run
    fail = []

    def launchctl(args, **kwargs):
        if args[0] != "launchctl":
            return original_run(args, **kwargs)
        verb = args[1]
        label = Path(args[-1]).stem if verb == "bootstrap" else args[-1].split("/")[-1]
        if verb == "print":
            text = "arguments = {\n" + "\n".join(loaded[label]["ProgramArguments"]) + "\n}\npid = 900\n" if label in loaded else ""
            return subprocess.CompletedProcess(args, 0 if label in loaded else 113, text, "")
        calls.append((verb, label))
        if fail and (verb, label) == fail[0]:
            fail.pop(0)
            return subprocess.CompletedProcess(args, 1, b"", b"fixture failure")
        if verb == "bootout":
            loaded.pop(label)
        elif verb == "bootstrap":
            loaded[label] = plistlib.loads(Path(args[-1]).read_bytes())
        return subprocess.CompletedProcess(args, 0, b"", b"")

    monkeypatch.setattr(activation.subprocess, "run", launchctl)
    return root, agents, target, loaded, calls, fail


def test_pair_adopts_target_without_changing_routes_or_cli_and_is_idempotent(managed):
    root, agents, target, loaded, calls, _ = managed
    before = {p.name: plistlib.loads(p.read_bytes()) for p in agents.glob("*.plist")}
    result = align_managed_runtime(str(target))
    assert result["status"] == "aligned"
    assert calls == [("bootout", "com.loopx.status"), ("bootout", "com.loopx.chat"),
        ("bootstrap", "com.loopx.status"), ("bootstrap", "com.loopx.chat")]
    for name, payload in loaded.items():
        assert payload["LoopXRuntimeBinding"]["schema_version"] == "loopx_managed_runtime_binding_v1"
        assert {k: v for k, v in payload.items() if k not in {"ProgramArguments", "LoopXRuntimeBinding"}} == {
            k: v for k, v in before[f"{name}.plist"].items() if k != "ProgramArguments"}
        observed = json.loads(subprocess.check_output(payload["ProgramArguments"], text=True))
        assert observed["home"] == "/original account"
        assert observed["python"] == sys.executable
        assert observed["args"][observed["args"].index("--runtime-root") + 1] == str(root)
    calls.clear()
    assert align_managed_runtime(str(target))["restarted_services"] == []
    assert calls == []


@pytest.fixture
def managed_with_observer(managed, monkeypatch):
    root, agents, target, loaded, calls, fail = managed
    # Chat's message store and the shared native account owner are different.
    account = agents.parent.parent / "shared native accounts"
    (account / "extensions/codex-native-accounts").mkdir(parents=True)
    (agents.parent.parent / "registry").write_text(json.dumps({
        "goals": [], "common_runtime_root": str(account),
    }))
    core = target.parent
    (core / "scripts").mkdir()
    target = target.rename(core / "scripts/loopx")
    (core / "loopx/extensions").mkdir(parents=True)
    (core / "loopx/extensions/chat_service_guard.py").touch()
    label = "com.loopx.codex-native-accounts"
    path = agents / f"{label}.plist"
    payload = {"Label": label, "ProgramArguments": ["/old/python", "-m",
        "loopx_codex_provider_routing.native", "watch", "--runtime-root", str(account)],
        "KeepAlive": True, "EnvironmentVariables": {"PATH": "/original/bin", "PYTHONPATH": "/old/core",
            "PYTHONHOME": "/old/python/home"}}
    path.write_bytes(plistlib.dumps(payload))
    loaded[label] = payload
    state = {"intent": None}
    held = set()

    class Owner:
        def conversation_subscriptions(self, *, codex_home):
            pytest.fail("service qualification must not enumerate accounts")

        def conversation_subscription(self, *, codex_home, slot, account_ref):
            pytest.fail("service qualification must not sign in or open a subscription")

        def __init__(self, runtime_root):
            assert runtime_root == account
            self.root = runtime_root / "extensions/codex-native-accounts"

        @contextmanager
        def _lock(self, *, name="lock"):
            assert name not in held
            held.add(name)
            try:
                yield
            finally:
                held.remove(name)

        def _load(self):
            assert held == {"lock", "api-relay-state.lock"}
            return state

    def observer_heartbeat(*_, **__):
        now = time.time()
        candidate = loaded[label]["ProgramArguments"][0] == sys.executable
        return {"build": "candidate" if candidate else "old",
            "relay_build": "candidate-relay" if candidate else "old-relay",
            "checked_at": now, "deadline_at": now + 60, "phase": "retrying"}

    native = SimpleNamespace(NativeAccounts=Owner, HostError=RuntimeError,
        __file__=str(Path(sys.executable).parent.parent / "provider" / "native.py"),
        OBSERVER_SCHEMA="observer-fixture", private_read=observer_heartbeat,
        observer_build_identity=lambda: {"build": "candidate", "relay_build": "candidate-relay"})
    monkeypatch.setitem(sys.modules, "loopx_codex_provider_routing.native", native)
    monkeypatch.setattr(managed_runtime, "_provider_pinned", lambda _: True)
    monkeypatch.setattr(managed_runtime, "_observer_lock_pid", lambda _: 900 if label in loaded else None)
    return agents, target, loaded, calls, fail, state, held, path


def test_provider_bound_core_adopts_original_observer_and_keeps_its_route(managed_with_observer):
    _, target, loaded, calls, _, _, held, path = managed_with_observer
    original = plistlib.loads(path.read_bytes())
    result = align_managed_runtime(str(target))
    assert result["readiness_verified"]
    assert calls == [("bootout", "com.loopx.status"), ("bootout", "com.loopx.chat"),
        ("bootout", path.stem), ("bootstrap", path.stem),
        ("bootstrap", "com.loopx.status"), ("bootstrap", "com.loopx.chat")]
    observer = loaded[path.stem]
    assert observer["ProgramArguments"] == [sys.executable, *original["ProgramArguments"][1:]]
    env = observer["EnvironmentVariables"]
    assert env["PYTHONPATH"] == env["LOOPX_RELEASE_ROOT"] == str(target.parent.parent)
    assert env["PATH"] == "/original/bin" and "PYTHONHOME" not in env
    assert not held
    calls.clear()
    assert align_managed_runtime(str(target))["restarted_services"] == []
    assert calls == []


@pytest.mark.parametrize("blocker", ["active_intent", "foreign_owner"])
def test_native_observer_hold_leaves_all_services_running(managed_with_observer, monkeypatch, blocker):
    agents, target, loaded, calls, _, state, held, path = managed_with_observer
    before = {p: p.read_bytes() for p in agents.glob("*.plist")}
    if blocker == "active_intent":
        state["intent"] = {"target": "fixture"}
        expected = activation.RuntimeActivationDeferred
        reason = "native_account_work_pending"
    else:
        monkeypatch.setattr(managed_runtime, "_observer_lock_pid", lambda _: 901)
        expected = ValueError
        reason = "native_observer_owner_unverified"
    with pytest.raises(expected, match=reason):
        align_managed_runtime(str(target))
    assert set(loaded) == {"com.loopx.status", "com.loopx.chat", path.stem}
    assert not calls and not held
    assert {p: p.read_bytes() for p in before} == before


@pytest.mark.parametrize("missing", ["conversation_subscription", "conversation_subscriptions"])
def test_observer_identity_alone_cannot_replace_managed_chat(managed_with_observer, monkeypatch, missing):
    agents, target, loaded, calls, _, _, held, path = managed_with_observer
    before = {p: p.read_bytes() for p in agents.glob("*.plist")}
    provider = sys.modules[managed_runtime._OBSERVER_MODULE]
    monkeypatch.delattr(provider.NativeAccounts, missing)
    with pytest.raises(activation.RuntimeActivationDeferred, match="native_observer_provider_upgrade_required"):
        align_managed_runtime(str(target), service="chat")
    assert set(loaded) == {"com.loopx.status", "com.loopx.chat", path.stem}
    assert not calls and not held
    assert {p: p.read_bytes() for p in before} == before


def test_core_only_activation_does_not_retarget_standalone_observer(managed_with_observer, monkeypatch):
    _, target, _, calls, _, _, _, path = managed_with_observer
    original = path.read_bytes()
    monkeypatch.setattr(managed_runtime, "_provider_pinned", lambda _: False)
    align_managed_runtime(str(target))
    assert path.read_bytes() == original
    assert all(label != path.stem for _, label in calls)


def test_core_only_update_preserves_an_adopted_provider_binding(managed_with_observer, monkeypatch):
    agents, target, _, calls, _, _, _, _ = managed_with_observer
    align_managed_runtime(str(target))
    calls.clear()
    before = {p: p.read_bytes() for p in agents.glob("*.plist")}
    monkeypatch.setattr(managed_runtime, "_provider_pinned", lambda _: False)
    with pytest.raises(activation.RuntimeActivationDeferred, match="native_observer_provider_binding_required"):
        align_managed_runtime(str(target))
    assert not calls
    assert {p: p.read_bytes() for p in before} == before


def test_provider_activation_leaves_another_account_root_alone(managed_with_observer):
    agents, target, _, calls, _, _, _, path = managed_with_observer
    registry = agents.parent.parent / "registry"
    registry.write_text(json.dumps({"goals": [], "common_runtime_root": str(agents / "other owner")}))
    original = path.read_bytes()
    align_managed_runtime(str(target))
    assert path.read_bytes() == original
    assert all(label != path.stem for _, label in calls)


def test_handoff_reads_relay_build_even_when_observer_build_matches(managed_with_observer, monkeypatch):
    _, target, _, _, _, _, _, _ = managed_with_observer
    native = sys.modules["loopx_codex_provider_routing.native"]
    read_heartbeat = native.private_read
    builds = []

    def readback(*args, **kwargs):
        value = read_heartbeat(*args, **kwargs)
        assert value["build"] == "candidate"
        if not builds:
            value["relay_build"] = "old-relay"
        builds.append(value["relay_build"])
        return value

    monkeypatch.setattr(native, "private_read", readback)
    assert align_managed_runtime(str(target))["readiness_verified"]
    assert builds[0] == "old-relay" and builds[1:] and set(builds[1:]) == {"candidate-relay"}


def test_failed_chat_readiness_rolls_back_observer_and_core(managed_with_observer, monkeypatch):
    agents, target, loaded, calls, _, _, held, path = managed_with_observer
    before = {p: p.read_bytes() for p in agents.glob("*.plist")}
    def unavailable(*_):
        raise RuntimeError("service_runtime_alignment_failed")
    monkeypatch.setattr(managed_runtime, "_verify_services", unavailable)
    with pytest.raises(RuntimeError, match="service_runtime_alignment_failed"):
        align_managed_runtime(str(target))
    assert {p: p.read_bytes() for p in before} == before
    assert loaded == {p.stem: plistlib.loads(content) for p, content in before.items()}
    assert calls[-3:] == [("bootstrap", path.stem), ("bootstrap", "com.loopx.status"),
        ("bootstrap", "com.loopx.chat")]
    assert not held and not (agents / ".loopx-runtime-activation.json").exists()


def test_interrupted_observer_handoff_restores_original_routes(managed_with_observer, monkeypatch):
    agents, target, loaded, calls, _, _, held, path = managed_with_observer
    before = {p: p.read_bytes() for p in agents.glob("*.plist")}
    write = managed_runtime.write_bytes_atomic
    def crash(plist, content, **kwargs):
        write(plist, content, **kwargs)
        if plist == path:
            raise KeyboardInterrupt("fixture process interruption")
    monkeypatch.setattr(managed_runtime, "write_bytes_atomic", crash)
    with pytest.raises(KeyboardInterrupt):
        align_managed_runtime(str(target))
    journal = agents / ".loopx-runtime-activation.json"
    assert journal.exists() and not loaded and not held
    monkeypatch.setattr(managed_runtime, "write_bytes_atomic", write)
    managed_runtime._recover_alignment(journal)
    assert {p: p.read_bytes() for p in before} == before
    assert loaded == {p.stem: plistlib.loads(content) for p, content in before.items()}
    assert calls[-3:] == [("bootstrap", path.stem), ("bootstrap", "com.loopx.status"),
        ("bootstrap", "com.loopx.chat")]
    assert not held and not journal.exists()


def test_mutable_cli_alias_cannot_hide_a_new_runtime_from_the_pair(managed):
    _, agents, target, loaded, calls, _ = managed
    alias = target.parent.parent / "installed alias" / "loopx"
    alias.parent.mkdir()
    alias.symlink_to(target)
    for path in agents.glob("*.plist"):
        payload = _retarget(plistlib.loads(path.read_bytes()), str(alias), sys.executable)
        path.write_bytes(plistlib.dumps(payload))
        loaded[path.stem] = payload
    original_routes = {label: managed_runtime._launcher(payload)[0][1:] for label, payload in loaded.items()}

    result = align_managed_runtime(str(alias))

    assert result["readiness_verified"] is True
    assert calls == [("bootout", "com.loopx.status"), ("bootout", "com.loopx.chat"),
        ("bootstrap", "com.loopx.status"), ("bootstrap", "com.loopx.chat")]
    for label, payload in loaded.items():
        executable, *args = managed_runtime._launcher(payload)[0]
        assert executable == str(target.resolve())
        assert args == original_routes[label]
    assert alias.is_symlink() and alias.resolve() == target.resolve()
    calls.clear()
    assert align_managed_runtime(str(alias))["restarted_services"] == []
    assert calls == []


def test_relative_alias_does_not_gain_activation_authority(managed, monkeypatch):
    _, agents, target, loaded, calls, _ = managed
    alias = target.parent.parent / "relative-alias"
    alias.symlink_to(target)
    before = {path: path.read_bytes() for path in agents.glob("*.plist")}
    monkeypatch.chdir(alias.parent)
    with pytest.raises(ValueError, match="service_runtime_unverified"):
        align_managed_runtime(alias.name)
    assert not calls and len(loaded) == 2
    assert {path: path.read_bytes() for path in before} == before


@pytest.mark.parametrize("rollback", [False, True])
def test_async_bootout_finishes_before_replacement_or_rollback(managed, monkeypatch, rollback):
    _, agents, target, loaded, _, _ = managed
    before = {p: p.read_bytes() for p in agents.glob("*.plist")}
    run = subprocess.run
    unloading = {}
    observations = []

    def launchctl(args, **kwargs):
        if args[0] != "launchctl":
            return run(args, **kwargs)
        verb = args[1]
        label = Path(args[-1]).stem if verb == "bootstrap" else args[-1].split("/")[-1]
        if verb == "bootout":
            payload = loaded[label]
            result = run(args, **kwargs)
            loaded[label] = payload
            unloading[label] = 2
            return result
        if verb == "print" and label in unloading:
            observations.append(label)
            if unloading[label]:
                unloading[label] -= 1
            else:
                unloading.pop(label)
                loaded.pop(label)
        if verb == "bootstrap" and label in loaded:
            return subprocess.CompletedProcess(args, 5, b"", b"job still unloading")
        return run(args, **kwargs)

    monkeypatch.setattr(activation.subprocess, "run", launchctl)
    if rollback:
        def unavailable(*_):
            raise RuntimeError("service_runtime_alignment_failed")
        monkeypatch.setattr(managed_runtime, "_verify_services", unavailable)
        with pytest.raises(RuntimeError, match="service_runtime_alignment_failed"):
            align_managed_runtime(str(target))
        assert {p: p.read_bytes() for p in before} == before
        assert loaded == {p.stem: plistlib.loads(content) for p, content in before.items()}
    else:
        assert align_managed_runtime(str(target))["status"] == "aligned"
    assert len(observations) == (12 if rollback else 6)
    assert not unloading
    assert not (agents / ".loopx-runtime-activation.json").exists()


@pytest.mark.parametrize("returncode", [1, 0])
def test_unload_requires_proved_absence_and_has_a_deadline(monkeypatch, returncode):
    monkeypatch.setattr(activation.subprocess, "run",
        lambda *a, **kw: subprocess.CompletedProcess(a, returncode, b"", b"unproved"))
    clock = iter([0, 10])
    monkeypatch.setattr(managed_runtime.time, "monotonic", lambda: next(clock))
    with pytest.raises(RuntimeError, match="service_runtime_alignment_failed"):
        managed_runtime._wait_unloaded("gui/1/com.loopx.chat")


def test_pending_chat_prevents_both_service_changes(managed):
    root, agents, target, loaded, calls, _ = managed
    store = ChatSessionStore(root)
    sid = store.create_session(goal_id="fixture", agent_id="fixture", adapter_kind="fake",
        upstream_thread_id="fixture")["session_id"]
    turn, _ = store.create_turn(sid, client_turn_id="pending", message="Keep accepted work.")
    before = {p: p.read_bytes() for p in agents.glob("*.plist")}
    with pytest.raises(activation.RuntimeActivationDeferred, match="chat_work_pending"):
        align_managed_runtime(str(target))
    assert not calls and len(loaded) == 2
    assert {p: p.read_bytes() for p in before} == before
    assert store.load_turn(sid, turn["turn_id"])["status"] == "queued"


@pytest.mark.parametrize("shell", [False, True])
@pytest.mark.parametrize("readiness_fails", [False, True])
@pytest.mark.parametrize("route", ["wrong_role", "option_value", "foreign_executable"])
def test_custom_status_route_keeps_its_accepted_chat_and_has_no_effects(
    managed, monkeypatch, shell, readiness_fails, route,
):
    root, agents, target, loaded, calls, _ = managed
    custom_root = root.parent / "custom chat"
    store = ChatSessionStore(custom_root)
    sid = store.create_session(goal_id="fixture", agent_id="fixture", adapter_kind="fake",
        upstream_thread_id="fixture")["session_id"]
    turn, _ = store.create_turn(sid, client_turn_id="pending", message="Keep accepted work.")
    args = ["/old/bin/loopx", "--runtime-root", str(custom_root)]
    if route == "option_value":
        args += ["--registry", "serve-status"]
    args += ["chat", "--host", "127.0.0.1", "--port", "8766"]
    if route == "foreign_executable":
        args[0], args[3] = "/custom/server", "serve-status"
    path = agents / "com.loopx.status.plist"
    payload = plistlib.loads(path.read_bytes())
    payload["ProgramArguments"] = ["/bin/sh", "-c", "exec " + shlex.join(args)] if shell else args
    path.write_bytes(plistlib.dumps(payload))
    loaded[path.stem] = payload
    before = {p: p.read_bytes() for p in agents.glob("*.plist")}
    def readiness(*_):
        if readiness_fails:
            raise RuntimeError("service_runtime_alignment_failed")
        pytest.fail("unverified source reached readiness after mutation")
    monkeypatch.setattr(managed_runtime, "_verify_services", readiness)
    with pytest.raises(ValueError, match="service_runtime_route_unverified"):
        align_managed_runtime(str(target))
    assert calls == []
    assert {p: p.read_bytes() for p in before} == before
    assert loaded == {p.stem: plistlib.loads(content) for p, content in before.items()}
    assert store.load_turn(sid, turn["turn_id"])["status"] == "queued"
    assert not (agents / ".loopx-runtime-activation.json").exists()


def test_recovery_rejects_a_journal_with_changed_role_or_data_route(managed):
    import base64

    _, agents, target, loaded, calls, _ = managed
    path = agents / "com.loopx.status.plist"
    original = path.read_bytes()
    candidate = plistlib.loads(original)
    candidate["ProgramArguments"][2] = candidate["ProgramArguments"][2].replace("serve-status", "chat")
    journal = agents / ".loopx-runtime-activation.json"
    journal.write_text(json.dumps({"schema_version": "loopx_managed_runtime_handoff_v1",
        "services": {path.stem: {"original": base64.b64encode(original).decode(),
            "candidate": base64.b64encode(plistlib.dumps(candidate)).decode()}}}))
    with pytest.raises(ValueError, match="service_runtime_route_unverified"):
        align_managed_runtime(str(target))
    assert calls == [] and len(loaded) == 2
    assert path.read_bytes() == original and journal.exists()


def test_recovery_reads_a_utf8_journal_under_a_locale_codec(tmp_path):
    journal = tmp_path / "handoff.json"
    journal.write_text(
        json.dumps(
            {
                "schema_version": "loopx_managed_runtime_handoff_v1",
                "note": "继续授权的工作",
                "services": {},
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    script = '''
import sys
from pathlib import Path
from loopx.hosts.managed_service_runtime import _recover_alignment

try:
    _recover_alignment(Path(sys.argv[1]))
except ValueError as exc:
    raise SystemExit(0 if str(exc) == "service_runtime_route_unverified" else 1)
raise SystemExit(2)
'''
    environment = {
        **os.environ,
        "PYTHONIOENCODING": "gbk",
        "PYTHONUTF8": "0",
        "PYTHONCOERCECLOCALE": "0",
        "LC_ALL": "C",
        "LANG": "C",
    }
    result = subprocess.run(
        [sys.executable, "-c", script, str(journal)],
        cwd=Path(__file__).resolve().parents[1],
        env=environment,
        capture_output=True,
        timeout=10,
    )

    assert result.returncode == 0, result.stderr.decode("utf-8", "replace")


def test_failed_second_bootstrap_restores_original_loaded_pair(managed):
    _, agents, target, loaded, calls, fail = managed
    before = {p: p.read_bytes() for p in agents.glob("*.plist")}
    fail.append(("bootstrap", "com.loopx.chat"))
    with pytest.raises(RuntimeError, match="service_runtime_alignment_failed"):
        align_managed_runtime(str(target))
    assert {p: p.read_bytes() for p in before} == before
    assert loaded == {p.stem: plistlib.loads(content) for p, content in before.items()}
    assert calls[-2:] == [("bootstrap", "com.loopx.status"), ("bootstrap", "com.loopx.chat")]


def test_startup_readback_failure_restores_both_original_services(managed, monkeypatch):
    _, agents, target, loaded, _, _ = managed
    before = {p: p.read_bytes() for p in agents.glob("*.plist")}
    def unavailable(*_):
        raise RuntimeError("service_runtime_alignment_failed")
    monkeypatch.setattr("loopx.hosts.managed_service_runtime._verify_services", unavailable)
    with pytest.raises(RuntimeError, match="service_runtime_alignment_failed"):
        align_managed_runtime(str(target))
    assert {p: p.read_bytes() for p in before} == before
    assert loaded == {p.stem: plistlib.loads(content) for p, content in before.items()}


def test_process_interruption_recovers_before_reapplying(managed, monkeypatch):
    from loopx.hosts import managed_service_runtime as runtime

    _, agents, target, loaded, calls, _ = managed
    original_write = runtime.write_bytes_atomic
    interrupted = False

    def crash(path, content, **kwargs):
        nonlocal interrupted
        original_write(path, content, **kwargs)
        if path.suffix == ".plist" and not interrupted:
            interrupted = True
            raise KeyboardInterrupt("fixture process interruption")

    monkeypatch.setattr(runtime, "write_bytes_atomic", crash)
    with pytest.raises(KeyboardInterrupt):
        align_managed_runtime(str(target))
    assert (agents / ".loopx-runtime-activation.json").exists()
    assert not loaded
    monkeypatch.setattr(runtime, "write_bytes_atomic", original_write)
    calls.clear()
    assert align_managed_runtime(str(target))["status"] == "aligned"
    assert calls[:2] == [("bootstrap", "com.loopx.status"), ("bootstrap", "com.loopx.chat")]
    assert len(loaded) == 2
    assert not (agents / ".loopx-runtime-activation.json").exists()


def test_edited_manager_source_prevents_signals_and_writes(managed):
    _, agents, target, loaded, calls, _ = managed
    changed = agents / "com.loopx.chat.plist"
    payload = plistlib.loads(changed.read_bytes())
    payload["ProgramArguments"] = ["/some/other/loopx", "chat"]
    changed.write_bytes(plistlib.dumps(payload))
    before = {p: p.read_bytes() for p in agents.glob("*.plist")}
    with pytest.raises(ValueError, match="service_runtime_route_unverified"):
        align_managed_runtime(str(target))
    assert not calls and len(loaded) == 2
    assert {p: p.read_bytes() for p in before} == before


@pytest.mark.parametrize("saved", [[], {"schema_version": "unknown"}])
def test_damaged_handoff_stops_before_any_service_mutation(managed, saved, monkeypatch):
    _, agents, target, loaded, calls, _ = managed
    monkeypatch.setattr(activation.sys, "platform", "darwin")
    journal = agents / ".loopx-runtime-activation.json"
    journal.write_text(json.dumps(saved))
    result = activation.activate_runtime_services(runtime_executable=str(target))
    assert result["ok"] is False
    assert result["reason"] == "service_runtime_route_unverified"
    assert not calls and len(loaded) == 2
    assert journal.exists()


def _installed_link(agents, target):
    installed = agents.parents[1] / ".local" / "bin" / "loopx"
    installed.parent.mkdir(parents=True)
    installed.symlink_to(target)
    return installed


def test_cli_update_moves_bound_pair_and_still_restarts_other_services(managed, monkeypatch):
    _, agents, target, loaded, calls, _ = managed
    align_managed_runtime(str(target))
    replacement = target.parent.parent / "next release" / "loopx"
    replacement.parent.mkdir()
    replacement.write_text(target.read_text().replace("new-revision", "next-revision"))
    replacement.chmod(0o700)
    installed = _installed_link(agents, replacement)
    other = agents / "com.loopx.project.status.plist"
    other.write_bytes(plistlib.dumps({"Label": other.stem, "ProgramArguments": ["/project/loopx", "serve-status"]}))
    loaded[other.stem] = plistlib.loads(other.read_bytes())
    monkeypatch.setattr(activation.sys, "platform", "darwin")
    calls.clear()
    result = activation.restart_services_for_runtime_activation(
        changes_applied=True, runtime_ready=True, installed_bin=installed)
    assert result["activation_pending"] is False
    assert set(result["restarted_services"]) == {"com.loopx.status", "com.loopx.chat", other.stem}
    assert calls[-1] == ("kickstart", other.stem)
    assert loaded[other.stem]["ProgramArguments"] == ["/project/loopx", "serve-status"]
    for kind in ("status", "chat"):
        assert str(replacement.resolve()) in loaded[f"com.loopx.{kind}"]["ProgramArguments"][2]


def test_python_installation_is_rechecked_inside_handoff_before_mutating_services(
    managed, monkeypatch,
):
    _, agents, target, _, calls, _ = managed
    align_managed_runtime(str(target))
    calls.clear()
    before = {path: path.read_bytes() for path in agents.glob("*.plist")}
    replacement = target.with_name("next-loopx")
    installed = {
        "schema_version": "loopx_runtime_identity_v1",
        "package_version": "2.4.0",
        "package_fingerprint": "sha256:" + "2" * 64,
    }
    doctor = {
        "ok": True, "scope": "installation_only", "service_runtime_identity": installed,
        "python": {"executable": sys.executable},
    }
    launcher = f"#!{sys.executable}\nprint({json.dumps(json.dumps(doctor))})\n"
    replacement.write_text(launcher)
    replacement.chmod(0o700)
    original_guard = managed_runtime._alignment_guard
    entered = []

    @contextmanager
    def replace_inside_handoff(*args):
        with original_guard(*args) as owner:
            entered.append(True)
            replacement.write_text(launcher.replace("2" * 64, "3" * 64))
            yield owner

    monkeypatch.setattr(activation.sys, "platform", "darwin")
    monkeypatch.setattr(managed_runtime, "_alignment_guard", replace_inside_handoff)
    result = activation.restart_services_for_runtime_activation(
        changes_applied=True, runtime_ready=True, installed_bin=replacement,
        installed_python_identity=installed,
    )

    assert entered
    assert result["package_identity_verified"] is False
    assert result["restart_status"] == "skipped_runtime_not_activated"
    assert result["restart_reason"] == "service_runtime_unverified"
    assert result["restarted_services"] == []
    assert not calls
    assert not (agents / ".loopx-runtime-activation.json").exists()
    assert {path: path.read_bytes() for path in before} == before


def test_python_update_checks_legacy_service_restart_inside_chat_fence(managed, monkeypatch):
    _, _, target, _, calls, _ = managed
    identity = json.loads(subprocess.check_output([str(target), "doctor"]))["service_runtime_identity"]
    original_guard = activation.managed_chat_activation_guard

    @contextmanager
    def replace_inside_guard(plists):
        with original_guard(plists):
            target.write_text(target.read_text().replace("new-revision", "different-revision"))
            yield

    monkeypatch.setattr(activation.sys, "platform", "darwin")
    monkeypatch.setattr(activation, "managed_chat_activation_guard", replace_inside_guard)
    result = activation.restart_services_for_runtime_activation(
        changes_applied=True, runtime_ready=True, installed_bin=target,
        installed_python_identity=identity,
    )

    assert result["package_identity_verified"] is False
    assert result["restart_status"] == "skipped_runtime_not_activated"
    assert calls == []


@pytest.mark.parametrize("mixed", [False, True])
@pytest.mark.parametrize("condition", ["same_install", "foreign_launcher", "loaded_mismatch", "wrong_http", "package_drift"])
def test_python_update_verifies_legacy_service_route_and_readback(managed, monkeypatch, mixed, condition):
    _, agents, target, loaded, calls, _ = managed
    legacy_path = agents / "com.loopx.project.status.plist"
    legacy_label = legacy_path.stem
    kickstart = ("kickstart", legacy_label)
    if mixed:
        align_managed_runtime(str(target))
        calls.clear()
    else:
        for path in agents.glob("com.loopx.*.plist"):
            path.unlink()
        loaded.clear()

    launcher = target.parent / "selected" / "loopx"
    launcher.parent.mkdir()
    launcher.write_bytes(target.read_bytes())
    launcher.chmod(0o700)
    identity = json.loads(subprocess.check_output([str(launcher), "doctor"]))["service_runtime_identity"]
    previous_identity = {**identity, "package_version": "2.1.0"}

    class Status(BaseHTTPRequestHandler):
        def do_GET(self):
            assert self.path == "/?readiness=1"
            active = identity if condition == "same_install" and kickstart in calls else previous_identity
            body = json.dumps({"source": "serve-status",
                "readiness": {"state": "ready"}, "runtime_identity": active}).encode()
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *_args):
            pass

    with ThreadingHTTPServer(("127.0.0.1", 0), Status) as server:
        thread = Thread(target=server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True)
        thread.start()
        try:
            route = target if condition == "foreign_launcher" else launcher
            arguments = [str(route), "serve-status", "--host", "127.0.0.1", "--port", str(server.server_port)]
            payload = {"Label": legacy_label, "ProgramArguments": arguments}
            original = plistlib.dumps(payload)
            legacy_path.write_bytes(original)
            loaded[legacy_label] = {**payload, "ProgramArguments":
                [str(target), *arguments[1:]]} if condition == "loaded_mismatch" else payload

            def verify(endpoints, expected):
                if legacy_path in endpoints:
                    _verify_services(endpoints, expected, timeout_seconds=0.25)

            original_guard = activation.managed_chat_activation_guard

            @contextmanager
            def guard(plists, **kwargs):
                with original_guard(plists, **kwargs):
                    if condition == "package_drift" and not plists:
                        launcher.write_text(launcher.read_text().replace("new-revision", "other-revision"))
                    yield

            monkeypatch.setattr(activation.sys, "platform", "darwin")
            monkeypatch.setattr(activation, "managed_chat_activation_guard", guard)
            monkeypatch.setattr(managed_runtime, "_verify_services", verify)
            result = activation.restart_services_for_runtime_activation(
                changes_applied=False, runtime_ready=True, installed_bin=launcher,
                installed_python_identity=identity,
            )
        finally:
            server.shutdown()
            thread.join(timeout=2)

    assert legacy_path.read_bytes() == original
    assert (kickstart in calls) is (condition in {"same_install", "wrong_http"})
    assert result["activation_pending"] is (condition != "same_install")
    expected_restarts = {"com.loopx.status", "com.loopx.chat"} if mixed else set()
    if condition == "same_install":
        expected_restarts.add(legacy_label)
        assert result["restart_status"] == "restarted"
    else:
        assert result["deferred_services"] == [legacy_label]
    if condition == "package_drift":
        assert result["package_identity_verified"] is False
    assert set(result["restarted_services"]) == expected_restarts


def test_unchanged_python_update_keeps_running_standard_services(managed, monkeypatch):
    _, _, _, _, calls, _ = managed
    monkeypatch.setattr(activation.sys, "platform", "darwin")
    installed = {"schema_version": "loopx_runtime_identity_v1", "package_version": "2.4.0",
        "package_fingerprint": "sha256:" + "1" * 64}
    monkeypatch.setattr(managed_runtime, "_serving_identity", lambda *_: installed)

    result = activation.restart_services_for_runtime_activation(
        changes_applied=False, runtime_ready=True, installed_python_identity=installed)

    assert result["restart_status"] == "already_active"
    assert result["restarted_services"] == []
    assert calls == []


@pytest.mark.parametrize("running_fingerprint, restart", [("1", True), ("2", False), ("legacy", True), (None, False)])
def test_same_launcher_retries_only_proven_stale_package_service(
    managed, monkeypatch, running_fingerprint, restart,
):
    _, agents, target, _, calls, _ = managed
    align_managed_runtime(str(target))
    calls.clear()
    before = {path: path.read_bytes() for path in agents.glob("*.plist")}
    installed = {"schema_version": "loopx_runtime_identity_v1", "package_version": "2.4.0",
        "release_id": None, "source_revision": None, "package_fingerprint": "sha256:" + "2" * 64}
    package_doctor = {"ok": True, "scope": "installation_only",
        "service_runtime_identity": installed, "python": {"executable": sys.executable}}
    target.write_text(f"#!{sys.executable}\nprint({json.dumps(json.dumps(package_doctor))})\n")

    def serving(_opener, path, _port):
        if path.stem != "com.loopx.status" or ("bootstrap", path.stem) in calls:
            return installed
        if running_fingerprint is None:
            return None
        if running_fingerprint == "legacy":
            return {key: value for key, value in installed.items() if key != "package_fingerprint"}
        return {**installed, "package_fingerprint": "sha256:" + running_fingerprint * 64}

    def verify(endpoints, expected):
        if not all(serving(None, path, port) == expected for path, port in endpoints.items()):
            raise RuntimeError("service_runtime_alignment_failed")

    monkeypatch.setattr(activation.sys, "platform", "darwin")
    monkeypatch.setattr(sys, "argv", ["-c"])
    monkeypatch.setattr(managed_runtime, "_serving_identity", serving)
    monkeypatch.setattr(managed_runtime, "_verify_services", verify)
    result = activation.restart_services_for_runtime_activation(
        changes_applied=False, runtime_ready=True, installed_python_identity=installed,
        installed_bin=target)

    assert {path: path.read_bytes() for path in before} == before
    assert result["activation_pending"] is (running_fingerprint is None)
    if restart:
        assert result["restart_status"] == "restarted"
        assert result["restarted_services"] == ["com.loopx.status"]
        assert calls == [("bootout", "com.loopx.status"), ("bootstrap", "com.loopx.status")]
    else:
        assert result["restart_status"] == ("failed" if running_fingerprint is None else "already_active")
        assert not calls


@pytest.mark.parametrize("shell", ["exec /old/loopx $(touch /tmp/no)",
    "exec /old/loopx chat | cat", "exec /old/loopx chat > out", "echo exec /old/loopx chat",
    'exec /old/loopx "$RUNTIME"', "exec /old/loopx `whoami`", "exec /old/loopx; echo done"])
def test_custom_shell_effects_are_not_rewritten(shell):
    with pytest.raises(ValueError):
        _retarget({"ProgramArguments": ["/bin/sh", "-c", shell]}, "/new/loopx", "/new/python")


@pytest.mark.skipif(sys.platform == "win32", reason="macOS launcher uses POSIX paths")
def test_direct_launcher_retains_environment_and_arguments():
    original = {"ProgramArguments": ["/old/loopx", "chat", "--runtime-root", "/original"],
        "EnvironmentVariables": {"CODEX_HOME": "/account"}}
    updated = _retarget(original, "/new/loopx", "/new/python")
    assert updated["ProgramArguments"] == ["/new/loopx", "chat", "--runtime-root", "/original"]
    assert updated["EnvironmentVariables"] == {"CODEX_HOME": "/account", "LOOPX_PYTHON": "/new/python"}
    assert "LOOPX_PYTHON" not in original["EnvironmentVariables"]


@pytest.mark.skipif(sys.platform != "darwin" or not os.environ.get("LOOPX_TEST_OLD_RUNTIME"),
    reason="opt-in real launchd test requires a selected old Core; see Desktop README")
def test_real_manager_switches_core_and_preserves_original_workspace(tmp_path, monkeypatch):
    """Only labels are redirected; manager, processes, HTTP and stores are real."""
    old = Path(os.environ["LOOPX_TEST_OLD_RUNTIME"]).resolve()
    target = Path(sys.executable).parent / "loopx"
    assert old.is_file() and target.is_file()
    home = tmp_path / "home"
    agents = home / "Library/LaunchAgents"
    agents.mkdir(parents=True)
    root = tmp_path / "original workspace"
    root.mkdir()
    registry = root / "registry.json"
    registry.write_text('{"goals":[]}')
    monkeypatch.setattr(Path, "home", staticmethod(lambda: home))
    alias = f"com.loopx.qa.{uuid.uuid4().hex}"
    domain = f"gui/{os.getuid()}"
    original_run = subprocess.run
    ports = {}
    for kind in ("status", "chat"):
        with socket.socket() as listener:
            listener.bind(("127.0.0.1", 0))
            ports[kind] = listener.getsockname()[1]
    assert ports["status"] != ports["chat"]

    def launchctl(args, **kwargs):
        if args[0] != "launchctl":
            return original_run(args, **kwargs)
        args = list(args)
        if args[1] in {"print", "bootout", "kickstart"}:
            for kind in ("status", "chat"):
                if args[-1] == f"{domain}/com.loopx.{kind}":
                    args[-1] = f"{domain}/{alias}.{kind}"
        if args[1] == "bootstrap":
            source = Path(args[-1])
            kind = source.stem.rsplit(".", 1)[-1]
            payload = plistlib.loads(source.read_bytes())
            payload["Label"] = f"{alias}.{kind}"
            mapped = tmp_path / f"{alias}.{kind}.plist"
            mapped.write_bytes(plistlib.dumps(payload))
            args[-1] = str(mapped)
        return original_run(args, **kwargs)

    monkeypatch.setattr(activation.subprocess, "run", launchctl)
    for kind in ("status", "chat"):
        args = [str(old), "--registry", str(registry), "--runtime-root", str(root),
            "serve-status" if kind == "status" else "chat", "--host", "127.0.0.1",
            "--port", str(ports[kind]), "--scan-path", str(root)]
        if kind == "chat":
            args += ["--no-open"]
        payload = {"Label": f"com.loopx.{kind}", "ProgramArguments": args, "RunAtLoad": True,
            "KeepAlive": True, "EnvironmentVariables": {"HOME": str(home), "LOOPX_USAGE_PING": "0",
                "CODEX_HOME": str(home / ".codex"), "PATH": os.environ.get("PATH", "")},
            "StandardErrorPath": str(tmp_path / f"{kind}.log"),
            "StandardOutPath": str(tmp_path / f"{kind}.out.log")}
        (agents / f"com.loopx.{kind}.plist").write_bytes(plistlib.dumps(payload))

    def read(kind, path, *, timeout=2):
        with urllib.request.urlopen(f"http://127.0.0.1:{ports[kind]}{path}", timeout=timeout) as response:
            return json.load(response)

    def ready():
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:
            try:
                status = read("status", "/?readiness=1")
                chat = read("chat", "/api/chat/capabilities")
                assert status["readiness"]["state"] == "ready"
                return status["runtime_identity"], chat["runtime_identity"]
            except (OSError, ValueError):
                time.sleep(0.1)
        pytest.fail("isolated real manager did not become ready")

    try:
        for kind in ("status", "chat"):
            result = launchctl(["launchctl", "bootstrap", domain, str(agents / f"com.loopx.{kind}.plist")], capture_output=True)
            assert result.returncode == 0, result.stderr
        before = ready()
        # A transient manager failure must restore the running original pair;
        # the next guarded attempt can then recover without data/config edits.
        launch = managed_runtime._launchctl
        interrupted = False

        def fail_once(*args):
            nonlocal interrupted
            if args[0] == "bootstrap" and args[-1].endswith("com.loopx.chat.plist") and not interrupted:
                interrupted = True
                raise RuntimeError("service_runtime_alignment_failed")
            return launch(*args)

        monkeypatch.setattr(managed_runtime, "_launchctl", fail_once)
        with pytest.raises(RuntimeError, match="service_runtime_alignment_failed"):
            align_managed_runtime(str(target))
        assert ready() == before
        started = time.monotonic()
        result = align_managed_runtime(str(target))
        after = ready()
        alignment_seconds = time.monotonic() - started
        assert before[0] != after[0]
        assert after == (result["runtime_identity"], result["runtime_identity"])
        assert read("chat", "/api/chat/sessions")["sessions"] == []
        # This full cold projection checks data routing, after readiness was
        # qualified separately. Its provider cost is not the startup budget.
        projection_started = time.monotonic()
        assert read("status", "/status.json", timeout=15)["registry"] == str(registry)
        projection_seconds = time.monotonic() - projection_started
        pids = [activation._managed_service_pid(agents / f"com.loopx.{k}.plist") for k in ports]
        for _ in range(3):
            assert align_managed_runtime(str(target))["restarted_services"] == []
            assert ready() == after
        assert pids == [activation._managed_service_pid(agents / f"com.loopx.{k}.plist") for k in ports]
        print(json.dumps({"alignment_seconds": round(alignment_seconds, 3),
            "cold_projection_seconds": round(projection_seconds, 3),
            "including_three_repeats_seconds": round(time.monotonic() - started, 3),
            "old_version": before[0]["package_version"], "new_version": after[0]["package_version"],
            "repeat_alignment_restarts": 0, "original_registry_retained": True}))
    finally:
        for kind in ports:
            original_run(["launchctl", "bootout", f"{domain}/{alias}.{kind}"], capture_output=True)



def test_verify_services_allows_production_startup_past_legacy_cutoff_and_enforces_90s_deadline(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    import io

    identity = {
        "schema_version": "loopx_runtime_identity_v1",
        "package_version": "2.4.0",
        "release_id": "20261120T000000Z",
        "source_revision": "deadbeef",
    }
    services = {
        tmp_path / "com.loopx.status.plist": 18766,
        tmp_path / "com.loopx.chat.plist": 18767,
    }
    clock = [0.0]

    class _FakeResponse(io.BytesIO):
        def __enter__(self):
            return self

        def __exit__(self, *args):
            self.close()
            return False

    class _FakeOpener:
        def open(self, url: str, timeout: float = 0.5):
            if clock[0] < 60.0:
                raise ConnectionRefusedError("starting up")
            if url.endswith("/?readiness=1"):
                payload = {
                    "ok": True,
                    "source": "serve-status",
                    "readiness": {"state": "ready"},
                    "runtime_identity": identity,
                }
            else:
                payload = {
                    "ok": True,
                    "schema_version": "loopx_chat_readiness_v1",
                    "state": "ready",
                    "runtime_identity": identity,
                }
            return _FakeResponse(json.dumps(payload).encode("utf-8"))

    monkeypatch.setattr(managed_runtime.urllib.request, "build_opener", lambda *_: _FakeOpener())
    monkeypatch.setattr(managed_runtime.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(
        managed_runtime.time,
        "sleep",
        lambda _seconds: clock.__setitem__(0, clock[0] + 1.0),
    )

    managed_runtime._verify_services(services, identity)
    assert clock[0] == 60.0

    clock[0] = 0.0

    class _NeverReadyOpener:
        def open(self, url: str, timeout: float = 0.5):
            raise ConnectionRefusedError("still unavailable")

    monkeypatch.setattr(managed_runtime.urllib.request, "build_opener", lambda *_: _NeverReadyOpener())
    with pytest.raises(RuntimeError, match="service_runtime_alignment_failed"):
        managed_runtime._verify_services(services, identity)
    assert clock[0] == 90.0


def _install_observer_handoff_harness(monkeypatch, loaded, calls, pid_map, *, on_bootout=None, on_bootstrap=None):
    lock_holder: list[int | None] = [pid_map.get("com.loopx.codex-native-accounts")]
    original_run = subprocess.run

    def launchctl(args, **kwargs):
        if args[0] != "launchctl":
            return original_run(args, **kwargs)
        verb = args[1]
        label = Path(args[-1]).stem if verb == "bootstrap" else args[-1].split("/")[-1]
        if verb == "print":
            if label not in loaded:
                return subprocess.CompletedProcess(args, 113, "", "")
            text = (
                "arguments = {\n"
                + "\n".join(loaded[label]["ProgramArguments"])
                + f"\n}}\npid = {pid_map[label]}\n"
            )
            return subprocess.CompletedProcess(args, 0, text, "")
        calls.append((verb, label))
        if verb == "bootout":
            loaded.pop(label, None)
            if on_bootout is not None:
                on_bootout(label, lock_holder)
        elif verb == "bootstrap":
            loaded[label] = plistlib.loads(Path(args[-1]).read_bytes())
            if on_bootstrap is not None:
                on_bootstrap(label, lock_holder)
        return subprocess.CompletedProcess(args, 0, b"", b"")

    monkeypatch.setattr(activation.subprocess, "run", launchctl)
    monkeypatch.setattr(managed_runtime, "_observer_lock_pid", lambda _: lock_holder[0])
    return lock_holder


def test_hosted_chat_contender_lock_hands_off_cleanly_to_standalone_observer(managed_with_observer, monkeypatch):
    _, target, loaded, calls, _, _, _, path = managed_with_observer
    pid_map = {
        "com.loopx.status": 903,
        "com.loopx.chat": 902,
        path.stem: 900,
    }

    def on_bootout(label, lock_holder):
        if label == "com.loopx.chat" and lock_holder[0] == 902:
            lock_holder[0] = None

    def on_bootstrap(label, lock_holder):
        if label == path.stem and lock_holder[0] is None:
            lock_holder[0] = 900

    lock_holder = _install_observer_handoff_harness(
        monkeypatch, loaded, calls, pid_map, on_bootout=on_bootout, on_bootstrap=on_bootstrap,
    )
    lock_holder[0] = 902
    result = align_managed_runtime(str(target))
    assert result["status"] == "aligned"
    assert result["readiness_verified"] is True
    assert lock_holder[0] == 900
    assert calls.index(("bootout", "com.loopx.chat")) < calls.index(("bootstrap", path.stem))
    assert calls.index(("bootstrap", path.stem)) < calls.index(("bootstrap", "com.loopx.chat"))


def test_hosted_chat_contender_still_rejects_foreign_observer_lock_owner(managed_with_observer, monkeypatch):
    agents, target, loaded, calls, _, _, held, path = managed_with_observer
    pid_map = {
        "com.loopx.status": 903,
        "com.loopx.chat": 902,
        path.stem: 900,
    }
    lock_holder = _install_observer_handoff_harness(monkeypatch, loaded, calls, pid_map)
    lock_holder[0] = 901
    before = {p: p.read_bytes() for p in agents.glob("*.plist")}
    with pytest.raises(ValueError, match="native_observer_owner_unverified"):
        align_managed_runtime(str(target))
    assert set(loaded) == {"com.loopx.status", "com.loopx.chat", path.stem}
    assert not calls and not held
    assert {p: p.read_bytes() for p in before} == before


def test_chat_only_update_waits_for_standalone_observer_reclaim_before_chat_restart(
    managed_with_observer, monkeypatch,
):
    agents, target, loaded, calls, _, _, _, path = managed_with_observer
    pid_map = {
        "com.loopx.status": 903,
        "com.loopx.chat": 902,
        path.stem: 900,
    }
    pre_retargeted = managed_runtime._retarget_observer(
        plistlib.loads(path.read_bytes()), sys.executable, target,
    )
    path.write_bytes(plistlib.dumps(pre_retargeted))
    loaded[path.stem] = pre_retargeted
    native = sys.modules["loopx_codex_provider_routing.native"]
    heartbeat_time = [time.time() - 120.0]

    def heartbeat_read(*_, **__):
        return {
            "build": "candidate",
            "relay_build": "candidate-relay",
            "checked_at": heartbeat_time[0],
            "deadline_at": time.time() + 60.0,
            "phase": "waiting",
        }

    monkeypatch.setattr(native, "private_read", heartbeat_read)
    events: list[tuple[str, int | None]] = []
    real_verify = managed_runtime._verify_observer

    def on_bootout(label, lock_holder):
        events.append((f"bootout:{label}", lock_holder[0]))
        if label == "com.loopx.chat" and lock_holder[0] == 902:
            lock_holder[0] = None

    def on_bootstrap(label, lock_holder):
        events.append((f"bootstrap:{label}", lock_holder[0]))

    lock_holder = _install_observer_handoff_harness(
        monkeypatch, loaded, calls, pid_map, on_bootout=on_bootout, on_bootstrap=on_bootstrap,
    )
    lock_holder[0] = 902

    def verify_reclaim(obs_path, owner, after, expected):
        # Standalone observer stays running across chat-only updates and reclaims after chat exits.
        if lock_holder[0] is None:
            lock_holder[0] = 900
            heartbeat_time[0] = max(time.time(), after)
        events.append(("verify_observer", lock_holder[0]))
        return real_verify(obs_path, owner, after, expected)

    monkeypatch.setattr(managed_runtime, "_verify_observer", verify_reclaim)
    result = align_managed_runtime(str(target))
    assert result["status"] == "aligned"
    assert lock_holder[0] == 900
    assert all(label != path.stem for _, label in calls)
    assert events.index(("bootout:com.loopx.chat", 902)) < events.index(("verify_observer", 900))
    assert events.index(("verify_observer", 900)) < events.index(("bootstrap:com.loopx.chat", 900))


def test_handoff_recovery_accepts_managed_chat_contender_lock_and_rejects_foreign(
    managed_with_observer, monkeypatch,
):
    import base64

    agents, target, loaded, calls, _, _, _, path = managed_with_observer
    pid_map = {
        "com.loopx.status": 903,
        "com.loopx.chat": 902,
        path.stem: 900,
    }
    originals = {p: p.read_bytes() for p in agents.glob("*.plist")}
    candidates = {}
    for p, raw in originals.items():
        payload = plistlib.loads(raw)
        upd = (
            managed_runtime._retarget_observer(payload, sys.executable, target)
            if p == path
            else managed_runtime._retarget(payload, str(target), sys.executable)
        )
        candidates[p] = plistlib.dumps(upd)
    journal = agents / ".loopx-runtime-activation.json"
    journal_payload = {
        "schema_version": "loopx_managed_runtime_handoff_v1",
        "services": {
            p.stem: {
                "original": base64.b64encode(originals[p]).decode(),
                "candidate": base64.b64encode(candidates[p]).decode(),
            }
            for p in originals
        },
    }
    lock_holder = _install_observer_handoff_harness(
        monkeypatch,
        loaded,
        calls,
        pid_map,
        on_bootout=lambda label, lh: lh.__setitem__(0, None) if label == "com.loopx.chat" else None,
        on_bootstrap=lambda label, lh: lh.__setitem__(0, 900) if label == path.stem else None,
    )

    # 1. Both observer and chat loaded while managed chat holds observer.lock.
    managed_runtime.write_json_atomic(journal, journal_payload, mode=0o600)
    lock_holder[0] = 902
    managed_runtime._recover_alignment(journal)
    assert not journal.exists()
    assert lock_holder[0] == 900
    assert {p: p.read_bytes() for p in originals} == originals

    # 2. Observer already unloaded (pid None) while managed chat still holds observer.lock.
    loaded.pop(path.stem, None)
    calls.clear()
    managed_runtime.write_json_atomic(journal, journal_payload, mode=0o600)
    lock_holder[0] = 902
    managed_runtime._recover_alignment(journal)
    assert not journal.exists()
    assert lock_holder[0] == 900
    assert ("bootstrap", path.stem) in calls

    # 3. Foreign PID holding observer.lock is still rejected without touching loaded services.
    managed_runtime.write_json_atomic(journal, journal_payload, mode=0o600)
    calls.clear()
    lock_holder[0] = 901
    with pytest.raises(ValueError, match="native_observer_owner_unverified"):
        managed_runtime._recover_alignment(journal)
    assert journal.exists() and not calls


def test_chat_alignment_ignores_stopped_status_while_full_service_still_verifies_it(
    managed, monkeypatch,
):
    root, agents, target, loaded, calls, _ = managed
    monkeypatch.setattr(activation.sys, "platform", "darwin")
    status_plist = agents / "com.loopx.status.plist"
    status_before = status_plist.read_bytes()
    loaded.pop("com.loopx.status")

    # Full-service alignment keeps requiring every installed standard service to be loaded.
    full = activation.activate_runtime_services(service="all", runtime_executable=str(target))
    assert full["ok"] is False
    assert full["service"] == "all"
    assert full["reason"] == "service_runtime_route_unverified"
    assert not calls

    # Desktop Core-only alignment succeeds even when optional Status plist exists but is stopped.
    chat_only = activation.activate_runtime_services(service="chat", runtime_executable=str(target))
    assert chat_only["ok"] is True
    assert chat_only["service"] == "chat"
    assert chat_only["status"] == "aligned"
    assert chat_only["readiness_verified"] is True
    assert chat_only["restarted_services"] == ["com.loopx.chat"]
    assert calls == [("bootout", "com.loopx.chat"), ("bootstrap", "com.loopx.chat")]
    assert "com.loopx.status" not in loaded
    assert status_plist.read_bytes() == status_before
    observed = json.loads(subprocess.check_output(loaded["com.loopx.chat"]["ProgramArguments"], text=True))
    assert observed["home"] == "/original account"
    assert observed["args"][observed["args"].index("--runtime-root") + 1] == str(root)


def test_chat_alignment_does_not_restart_loaded_status_and_preserves_route_guards(
    managed, monkeypatch,
):
    _, agents, target, loaded, calls, _ = managed
    monkeypatch.setattr(activation.sys, "platform", "darwin")
    status_plist = agents / "com.loopx.status.plist"
    status_before = status_plist.read_bytes()

    result = activation.activate_runtime_services(service="chat", runtime_executable=str(target))
    assert result["ok"] is True
    assert result["service"] == "chat"
    assert result["status"] == "aligned"
    assert result["readiness_verified"] is True
    assert result["restarted_services"] == ["com.loopx.chat"]
    assert calls == [("bootout", "com.loopx.chat"), ("bootstrap", "com.loopx.chat")]
    assert status_plist.read_bytes() == status_before
    assert "LoopXRuntimeBinding" not in loaded["com.loopx.status"]
    assert loaded["com.loopx.chat"]["LoopXRuntimeBinding"]["schema_version"] == "loopx_managed_runtime_binding_v1"

    # Idempotent when Chat is already aligned; loaded Status remains untouched.
    calls.clear()
    again = activation.activate_runtime_services(service="chat", runtime_executable=str(target))
    assert again["ok"] is True
    assert again["restarted_services"] == []
    assert not calls

    # Route verification and unknown service fail closed under Core-only alignment too.
    with pytest.raises(ValueError, match="service_runtime_route_unverified"):
        align_managed_runtime(str(target), service="status")
    chat_plist = agents / "com.loopx.chat.plist"
    tampered = plistlib.loads(chat_plist.read_bytes())
    tampered["ProgramArguments"] = ["/some/other/loopx", "chat"]
    chat_plist.write_bytes(plistlib.dumps(tampered))
    rejected = activation.activate_runtime_services(service="chat", runtime_executable=str(target))
    assert rejected["ok"] is False
    assert rejected["reason"] == "service_runtime_route_unverified"
    assert not calls


@pytest.fixture
def rolling_pair(managed, monkeypatch):
    from loopx.hosts import chat_rollout
    from loopx.release_manifest import release_runtime_identity
    _, agents, _, loaded, calls, _ = managed
    label = "com.loopx.chat"
    plist = agents / f"{label}.plist"
    targets = {}
    for name in ("first", "second"):
        root = agents.parent / "releases" / name
        (root / "scripts").mkdir(parents=True)
        (root / "loopx/hosts").mkdir(parents=True)
        (root / "loopx/hosts/chat_rollout.py").touch()
        (root / "release.json").write_text(json.dumps({"release_id": name, "source": {"git_commit": name}}))
        target = root / "scripts/loopx"
        target.touch()
        targets[name] = target, release_runtime_identity(root)
    payload = loaded[label]
    payload["ProgramArguments"][2] += " --no-open"
    plist.write_bytes(plistlib.dumps(payload))
    interpreter = [sys.executable]
    monkeypatch.setattr(managed_runtime, "_qualified_runtime",
                        lambda name: (*targets[name], interpreter[0]))
    rolls = []
    monkeypatch.setattr(chat_rollout, "request_roll", lambda *args: rolls.append(args))
    monkeypatch.setattr(chat_rollout, "check_roll", lambda *args: None)
    monkeypatch.setenv("LOOPX_CHAT_ROLLING", "1")
    assert align_managed_runtime("first", service="chat")["restarted_services"] == [label]
    bootstrap = plist.read_bytes()
    binding = loaded[label]["EnvironmentVariables"][chat_rollout.BINDING]
    calls.clear()
    monkeypatch.delenv("LOOPX_CHAT_ROLLING")
    return targets, interpreter, rolls, binding, bootstrap


def test_compatible_chat_roll_keeps_the_bootstrap_but_changed_python_needs_idle(managed, rolling_pair, monkeypatch):
    from loopx.hosts import chat_rollout
    _, agents, _, loaded, calls, _ = managed
    targets, interpreter, rolls, binding, bootstrap = rolling_pair
    label = "com.loopx.chat"
    plist = agents / f"{label}.plist"
    for name in ("second", "first"):
        assert align_managed_runtime(name, service="chat")["restarted_services"] == []
        assert not calls and plist.read_bytes() == bootstrap
        assert rolls[-1] == (binding, 900, targets[name][1])
    interpreter[0] += "-alternate"
    assert align_managed_runtime("second", service="chat")["restarted_services"] == [label]
    assert loaded[label]["EnvironmentVariables"][chat_rollout.BINDING] != binding
    monkeypatch.setenv("LOOPX_CHAT_ROLLING", "0")
    assert align_managed_runtime("second", service="chat")["restarted_services"] == [label]
    assert chat_rollout.BINDING not in loaded[label]["EnvironmentVariables"]


@pytest.mark.parametrize("entry", ["explicit", "updater", "already_aligned"])
def test_full_update_keeps_busy_listener_and_verifies_status(managed, rolling_pair, monkeypatch, entry):
    root, agents, _, loaded, calls, _ = managed
    targets, _, rolls, binding, bootstrap = rolling_pair
    target, identity = targets["second"]
    chat, status = "com.loopx.chat", "com.loopx.status"
    if entry == "already_aligned":
        loaded[status] = _retarget(loaded[status], str(target), sys.executable)
        (agents / f"{status}.plist").write_bytes(plistlib.dumps(loaded[status]))
    store = ChatSessionStore(root)
    sid = store.create_session(goal_id="fixture", agent_id="fixture", adapter_kind="fake",
        upstream_thread_id="fixture")["session_id"]
    turn, _ = store.create_turn(sid, client_turn_id="pending", message="Keep accepted work.")
    checked = []

    def verify(services, expected):
        assert expected == identity
        checked.extend((path.stem, len(rolls)) for path in services)

    monkeypatch.setattr(managed_runtime, "_verify_services", verify)
    if entry == "updater":
        installed = _installed_link(agents, target)
        qualify = managed_runtime._qualified_runtime
        monkeypatch.setattr(managed_runtime, "_qualified_runtime",
                            lambda name: qualify("second") if Path(name) == installed else qualify(name))
        monkeypatch.setattr(activation.sys, "platform", "darwin")
        result = activation.restart_services_for_runtime_activation(
            changes_applied=True, runtime_ready=True, installed_bin=installed)
        assert result["activation_pending"] is False
    else:
        result = align_managed_runtime("second")
    assert result["restarted_services"] == ([] if entry == "already_aligned" else [status])
    assert calls == ([] if entry == "already_aligned" else [("bootout", status), ("bootstrap", status)])
    assert (status, 0) in checked and (chat, 1) in checked
    assert rolls == [(binding, 900, identity)]
    assert (agents / f"{chat}.plist").read_bytes() == bootstrap
    assert str(target) in loaded[status]["ProgramArguments"][2]
    assert store.load_turn(sid, turn["turn_id"])["status"] == "queued"
    calls.clear()
    assert align_managed_runtime("second")["restarted_services"] == []
    assert not calls


@pytest.mark.parametrize("reply", [
    "lost", "timeout", "reset", "wrong_release", "changed_listener", "refused", "malformed",
])
def test_roll_reconciles_only_lost_replies_with_the_same_healthy_listener(
    managed, rolling_pair, monkeypatch, tmp_path, reply,
):
    from loopx.hosts import chat_rollout
    _, agents, _, loaded, calls, _ = managed
    targets, _, _, binding, bootstrap = rolling_pair
    target, identity = targets["second"]
    status, chat = "com.loopx.status", "com.loopx.chat"
    before = loaded[status]
    sent, checked = [], []
    monkeypatch.chdir(tmp_path)

    def directory(key):
        assert key == binding
        return Path(".")

    monkeypatch.setattr(chat_rollout, "directory", directory)
    monkeypatch.setattr(chat_rollout, "request_roll", request_roll)

    def receive_reply(client):
        with server.accept()[0] as peer:
            sent.append(receive(peer))
            if reply == "refused":
                chat_rollout.send(peer, {"ready": None})
            if reply == "malformed":
                chat_rollout.send(peer, {"ready": targets["first"][1]})
            if reply == "timeout":
                raise TimeoutError
            if reply == "reset":
                raise ConnectionResetError
        return receive(client)

    def serving(_, path, port):
        checked.append(path.stem)
        if path.stem == chat:
            if reply == "wrong_release":
                return targets["first"][1]
            if reply == "changed_listener":
                loaded[chat] = {**loaded[chat], "ProgramArguments": ["unrelated"]}
        return identity

    monkeypatch.setattr(chat_rollout, "receive", receive_reply)
    monkeypatch.setattr(managed_runtime, "_serving_identity", serving)
    monkeypatch.setattr(managed_runtime, "_verify_services",
                        lambda *args: _verify_services(*args, timeout_seconds=.25))
    with socket.socket(socket.AF_UNIX) as server:
        server.bind("control")
        server.listen(1)
        server.settimeout(2)
        if reply in {"lost", "timeout", "reset"}:
            assert align_managed_runtime("second")["restarted_services"] == [status]
            assert str(target) in loaded[status]["ProgramArguments"][2]
            assert calls == [("bootout", status), ("bootstrap", status)]
        else:
            with pytest.raises(RuntimeError):
                align_managed_runtime("second")
            assert loaded[status] == before
        assert sent == [{"pid": 900, "identity": identity}]
        assert (chat in checked) == (reply not in {"refused", "malformed"})
        assert (agents / f"{chat}.plist").read_bytes() == bootstrap


@pytest.mark.parametrize("failure", ["status", "drain", "drift", "chat"])
def test_full_roll_checks_status_first_and_restores_it_on_failed_switch(
    managed, rolling_pair, monkeypatch, failure,
):
    from loopx.hosts import chat_rollout
    _, agents, _, loaded, calls, _ = managed
    _, _, rolls, _, bootstrap = rolling_pair
    chat, status = "com.loopx.chat", "com.loopx.status"
    old_status = (agents / f"{status}.plist").read_bytes()

    def verify(services, _identity):
        if failure == "drift" and any(path.stem == status for path in services):
            loaded[chat] = {**loaded[chat], "ProgramArguments": ["unrelated"]}
        if any(path.stem == f"com.loopx.{failure}" for path in services):
            raise RuntimeError("service_runtime_alignment_failed")

    def decline(*args):
        rolls.append(args)
        raise activation.RuntimeActivationDeferred("chat_work_pending", [chat])

    monkeypatch.setattr(managed_runtime, "_verify_services", verify)
    if failure == "drain":
        monkeypatch.setattr(chat_rollout, "request_roll", decline)
    error = activation.RuntimeActivationDeferred if failure == "drain" else RuntimeError
    with pytest.raises(error, match="chat_work_pending" if failure == "drain" else "service_runtime"):
        align_managed_runtime("second")
    assert len(rolls) == int(failure in {"chat", "drain"})
    assert (agents / f"{status}.plist").read_bytes() == old_status
    assert loaded[status] == plistlib.loads(old_status)
    assert (agents / f"{chat}.plist").read_bytes() == bootstrap
    assert not (agents / ".loopx-runtime-activation.json").exists()
    assert all(label == status for _, label in calls)


def test_full_roll_still_fences_changed_interpreter(managed, rolling_pair):
    root, _, _, _, calls, _ = managed
    _, interpreter, rolls, _, _ = rolling_pair
    interpreter[0] += "-alternate"
    store = ChatSessionStore(root)
    sid = store.create_session(goal_id="fixture", agent_id="fixture", adapter_kind="fake",
        upstream_thread_id="fixture")["session_id"]
    turn, _ = store.create_turn(sid, client_turn_id="pending", message="Keep accepted work.")
    with pytest.raises(activation.RuntimeActivationDeferred, match="chat_work_pending"):
        align_managed_runtime("second")
    assert not rolls and not calls
    assert store.load_turn(sid, turn["turn_id"])["status"] == "queued"


def test_full_roll_rebinds_changed_interpreter_at_idle(managed, rolling_pair):
    from loopx.hosts import chat_rollout
    _, _, _, loaded, _, _ = managed
    _, interpreter, rolls, binding, _ = rolling_pair
    interpreter[0] += "-alternate"
    assert "com.loopx.chat" in align_managed_runtime("second")["restarted_services"]
    assert not rolls
    assert loaded["com.loopx.chat"]["EnvironmentVariables"][chat_rollout.BINDING] != binding


def test_status_only_journal_recovers_without_waiting_for_chat(managed, rolling_pair, monkeypatch):
    root, agents, _, _, calls, _ = managed
    targets, _, rolls, binding, bootstrap = rolling_pair
    store = ChatSessionStore(root)
    sid = store.create_session(goal_id="fixture", agent_id="fixture", adapter_kind="fake",
        upstream_thread_id="fixture")["session_id"]
    turn, _ = store.create_turn(sid, client_turn_id="pending", message="Already accepted.")
    write = managed_runtime.write_bytes_atomic

    def crash(path, content, **kwargs):
        write(path, content, **kwargs)
        if path.stem == "com.loopx.status":
            raise KeyboardInterrupt("fixture process interruption")

    with monkeypatch.context() as patch:
        patch.setattr(managed_runtime, "write_bytes_atomic", crash)
        with pytest.raises(KeyboardInterrupt):
            align_managed_runtime("second")
    journal = agents / ".loopx-runtime-activation.json"
    assert set(json.loads(journal.read_text())["services"]) == {"com.loopx.status"}
    assert not rolls
    assert align_managed_runtime("second")["restarted_services"] == ["com.loopx.status"]
    assert rolls == [(binding, 900, targets["second"][1])]
    assert not journal.exists()
    assert (agents / "com.loopx.chat.plist").read_bytes() == bootstrap
    assert all(label == "com.loopx.status" for _, label in calls)
    assert store.load_turn(sid, turn["turn_id"])["status"] == "queued"


def test_explicit_opt_out_applies_to_full_service_updates(managed, rolling_pair, monkeypatch):
    from loopx.hosts import chat_rollout
    _, _, _, loaded, _, _ = managed
    _, _, rolls, _, _ = rolling_pair
    monkeypatch.setenv("LOOPX_CHAT_ROLLING", "0")
    assert set(align_managed_runtime("second")["restarted_services"]) == {"com.loopx.chat", "com.loopx.status"}
    assert chat_rollout.BINDING not in loaded["com.loopx.chat"]["EnvironmentVariables"]
    assert not rolls


def test_draining_listener_defers_before_any_status_restart(managed, rolling_pair, monkeypatch):
    from loopx.hosts import chat_rollout
    _, agents, _, _, calls, _ = managed
    targets, _, rolls, binding, _ = rolling_pair
    plists = {p: p.read_bytes() for p in agents.glob("*.plist")}
    checks = []

    def draining(*args):
        checks.append(args)
        raise activation.RuntimeActivationDeferred("chat_work_pending", ["com.loopx.chat"])

    monkeypatch.setattr(chat_rollout, "check_roll", draining)
    with pytest.raises(activation.RuntimeActivationDeferred, match="chat_work_pending"):
        align_managed_runtime("second")
    assert checks == [(binding, 900, targets["second"][1])]
    assert not calls and not rolls
    assert plists == {p: p.read_bytes() for p in agents.glob("*.plist")}


@pytest.mark.parametrize("drift", ["stable", "retarget", "registry", "symlink", "removed", "truncated"])
def test_full_roll_rechecks_observer_binding_after_status(
    managed, rolling_pair, managed_with_observer, monkeypatch, drift,
):
    root, agents, _, loaded, calls, _ = managed
    targets, _, rolls, _, bootstrap = rolling_pair
    *_, observer = managed_with_observer
    for launcher, _ in targets.values():
        guard = launcher.parent.parent / "loopx/extensions/chat_service_guard.py"
        guard.parent.mkdir()
        guard.touch()
    first, second = targets["first"][0], targets["second"][0]
    initial = managed_runtime._retarget_observer(loaded[observer.stem], sys.executable, first)
    loaded[observer.stem] = initial
    observer.write_bytes(plistlib.dumps(initial))
    status = agents / "com.loopx.status.plist"
    before = status.read_bytes()
    store = ChatSessionStore(root)
    sid = store.create_session(goal_id="fixture", agent_id="fixture", adapter_kind="fake",
                               upstream_thread_id="fixture")["session_id"]
    pending, _ = store.create_turn(sid, client_turn_id="queued", message="Keep accepted work.")

    def after_status(endpoints, expected):
        if status not in endpoints:
            return
        assert expected == targets["second"][1] and not rolls
        if drift == "retarget":
            new = managed_runtime._retarget_observer(initial, sys.executable, second)
            observer.write_bytes(plistlib.dumps(new))
            loaded[observer.stem] = new
        elif drift == "registry":
            registry = agents.parent.parent / "registry"
            registry.write_text(json.dumps({"goals": [], "common_runtime_root": str(agents / "other")}))
        elif drift == "symlink":
            saved = observer.rename(observer.with_suffix(".copy"))
            observer.symlink_to(saved)
        elif drift == "removed":
            observer.unlink()
        elif drift == "truncated":
            observer.write_bytes(b'<?xml version="1.0"?><plist version="1.0"><dict>')

    monkeypatch.setattr(managed_runtime, "_verify_services", after_status)
    if drift == "stable":
        assert align_managed_runtime("second")["restarted_services"] == [status.stem]
        assert len(rolls) == 1
    else:
        with pytest.raises(RuntimeError, match="service_runtime_alignment_failed"):
            align_managed_runtime("second")
        assert not rolls and status.read_bytes() == before and loaded[status.stem] == plistlib.loads(before)
    assert (agents / "com.loopx.chat.plist").read_bytes() == bootstrap
    assert not (agents / ".loopx-runtime-activation.json").exists()
    assert all(label == status.stem for _, label in calls)
    assert store.load_turn(sid, pending["turn_id"])["status"] == "queued"
