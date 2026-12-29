"""Update intent, progress and detached observation without live user state."""

import argparse
import json
import os
from pathlib import Path
import subprocess
import sys
import time
import zipfile
import zipimport

import pytest

from loopx import file_lock
from loopx.cli_commands.support_control_update_progress import UpdateProgress
from loopx.cli_commands import update_operation as operations
from loopx.self_update import build_update_plan, _source_config, _installer_env_for_source
from test_self_update_runtime_activation import doctor_payload


def test_installed_channel_and_pinned_ref_survive_both_update_entrypoints(monkeypatch):
    for name in ("LOOPX_REF", "LOOPX_REPO", "LOOPX_ARCHIVE_URL"):
        monkeypatch.delenv(name, raising=False)
    for ref in ("main", "stable", "f" * 40):
        plan = build_update_plan(doctor_payload=doctor_payload(source_ref=ref))
        assert plan["source"]["ref"] == ref
        assert plan["source"]["ref_source"] == "installed_manifest"
        assert plan["source"]["distribution"] == "runtime"
    assert _source_config(repo=None, ref=None, archive_url=None)["ref"] == "stable"


def test_runtime_check_uses_one_qualified_version_and_revision(monkeypatch):
    from loopx.cli_commands import update_source
    def no_branch_probe(*_args):
        raise AssertionError("The mutable branch version must not describe a qualified artifact")
    monkeypatch.setattr("loopx.self_update._source_version_check", no_branch_probe)
    monkeypatch.setattr(update_source, "resolve_artifact", lambda *_: {
        "source_revision": "2" * 40, "package_version": "1.2.3"})
    monkeypatch.setattr(update_source, "target_direction", lambda *_: "ahead")
    plan = build_update_plan(action="check", doctor_payload=doctor_payload(), resolve_remote=True)
    assert plan["source"]["resolved_revision"] == "2" * 40
    assert plan["source_version_check"]["version"] == "1.2.3"


@pytest.mark.parametrize("direction,accepted", [("ahead", True), ("identical", True), ("behind", False), ("diverged", False), ("unknown", False)])
def test_target_is_resolved_before_any_mutation_and_downgrade_needs_intent(monkeypatch, direction, accepted):
    from loopx.cli_commands import update_source
    artifact = {"source_revision": "2" * 40, "package_version": "1.0.0"}
    monkeypatch.setattr(update_source, "resolve_artifact", lambda *_: artifact)
    monkeypatch.setattr(update_source, "target_direction", lambda *_: direction)
    plan = build_update_plan(action="apply", doctor_payload=doctor_payload(), resolve_remote=True)
    assert plan["source"]["resolved_revision"] == artifact["source_revision"]
    assert plan["plan"]["apply_supported"] is accepted
    override = build_update_plan(action="apply", doctor_payload=doctor_payload(), resolve_remote=True, allow_downgrade=True)
    assert override["plan"]["apply_supported"] is True


def test_installer_uses_frozen_revision_but_persists_channel_and_proxy(monkeypatch):
    monkeypatch.setenv("HTTPS_PROXY", "http://operator-proxy.invalid:8080")
    source = _source_config(repo=None, ref="main", archive_url=None, build_from_source=True)
    source["resolved_revision"] = "b" * 40
    env = _installer_env_for_source(source)
    assert env["LOOPX_REF"] == "b" * 40
    assert env["LOOPX_UPDATE_CHANNEL"] == "main"
    assert env["HTTPS_PROXY"] == "http://operator-proxy.invalid:8080"
    assert env["LOOPX_BUILD_FROM_SOURCE"] == "1"


def test_json_stdout_is_final_only_and_heartbeat_does_not_invent_progress(tmp_path, capsys):
    progress = UpdateProgress(json_output=True, status_path=tmp_path / "status.json")
    try:
        progress.report({"stage": "download", "received": 1024, "total": None})
        progress.changed -= 11
        progress._write()
        captured = capsys.readouterr()
        assert captured.out == ""
        events = [json.loads(line) for line in captured.err.splitlines()]
        assert events[-1]["total"] is None and events[-1]["stalled"] is True
        assert events[0]["operation_id"] == events[-1]["operation_id"]
        assert events[-1]["last_progress_at"] < events[-1]["updated_at"] - 10
        assert json.loads((tmp_path / "status.json").read_text())["received"] == 1024
    finally:
        progress.stop()


def test_active_worker_is_reattached_and_status_never_starts_an_install(tmp_path, monkeypatch):
    monkeypatch.setenv("LOOPX_UPDATE_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.setenv("LOOPX_BIN_DIR", str(tmp_path / "bin"))
    root = operations.operation_root()
    operation_id = "c" * 32
    folder = root / operation_id
    folder.mkdir()
    operations.atomic_json(root / f"{operations.installation_key()}.active.json", {"operation_id": operation_id})
    operations.atomic_json(folder / "status.json", {"operation_id": operation_id,
        "status": "running", "pid": os.getpid(), "updated_at": time.time()})

    # Keep the real update lock while supplying a fixture machine identity.
    # macOS normally discovers it through ioreg, which also spawns a process.
    monkeypatch.setattr(file_lock, "lock_holder_machine_id", lambda: "a" * 24)

    def no_spawn(*_args, **_kwargs):
        raise AssertionError("A second installation must not start")

    monkeypatch.setattr(subprocess, "Popen", no_spawn)
    args = argparse.Namespace(command="update", runtime_root=None, timeout_seconds=30)
    registry = tmp_path / "registry.json"
    with pytest.raises(ValueError, match="update status"):
        operations.start_or_observe(args, registry)
    real = operations._worker_request(args, registry, False, operations.installation_key())
    operations.atomic_json(folder / "request.json", real)
    result = operations.start_or_observe(args, registry)
    assert result["operation_id"] == operation_id and result["reattached"] is True
    assert operations.read_operation()["status"] == "running"
    for edits in ({"command": "upgrade"}, {"source": True}, {"ref": "v2"},
                  {"runtime_root": "another-runtime"}, {"allow_downgrade": True}):
        other = argparse.Namespace(**{**vars(args), **edits})
        with pytest.raises(ValueError, match="update status"):
            operations.start_or_observe(other, registry)
    with monkeypatch.context() as private:
        private.setenv("LOOPX_REF", "different-channel")
        with pytest.raises(ValueError, match="update status"):
            operations.start_or_observe(args, registry)
    assert operations.read_operation()["status"] == "running"
    # Desktop restarts with the caller's explicit CLI. The installation lock is shared,
    # but a different runtime selection cannot borrow this operation's result.
    with monkeypatch.context() as desktop:
        args.command = "upgrade"
        first = str(tmp_path / "runtime A" / "loopx")
        desktop.setenv("LOOPX_BIN", first)
        key = operations.installation_key()
        pinned = operations._worker_request(args, registry, False, key)
        assert first not in json.dumps(pinned)
        operations.atomic_json(folder / "request.json", pinned)
        assert operations.start_or_observe(args, registry)["reattached"]
        for selected in (str(tmp_path / "runtime B" / "loopx"), ""):
            desktop.setenv("LOOPX_BIN", selected)
            assert operations.installation_key() == key
            with pytest.raises(operations.ActiveUpdateConflict, match="update status"):
                operations.start_or_observe(args, registry)
        desktop.setenv("LOOPX_BIN", "selected-cli")
        other = operations._worker_request(args, registry, False, key)
        desktop.setenv("PATH", str(tmp_path))
        assert operations._worker_request(args, registry, False, key) != other
    operations.atomic_json(folder / "result.json", {"ok": False, "error": "activation failed"})
    assert operations.read_operation()["status"] == "failed"


def test_detached_command_reconnects_only_to_its_own_installation_request(tmp_path, monkeypatch):
    from loopx.cli_commands import support_control_update as command

    monkeypatch.setenv("LOOPX_UPDATE_STATE_DIR", str(tmp_path / "updates"))
    monkeypatch.delenv("LOOPX_UPDATE_WORKER", raising=False)
    monkeypatch.setattr(file_lock, "lock_holder_machine_id", lambda: "a" * 24)
    launched = []

    def launch(argv, **_kwargs):
        launched.append(argv)
        return argparse.Namespace(pid=os.getpid())

    monkeypatch.setattr(subprocess, "Popen", launch)
    parser = argparse.ArgumentParser()
    command.register_update_command(parser.add_subparsers(dest="command"), lambda _parser: None)

    def run(*argv):
        args = parser.parse_args([*argv, "--background"])
        args.runtime_root = None
        values = []
        code = command.handle_update_command(
            args, registry_path=tmp_path / "registry.json", registry_was_supplied=True,
            print_payload=lambda value, _, renderer: values.append((value, renderer(value))),
            output_format=lambda _: "markdown",
        )
        return code, *values[0]

    code, original, _ = run("update", "apply")
    assert code == 0 and original["reattached"] is False
    code, same, _ = run("update", "apply")
    assert code == 0 and same["reattached"] and same["operation_id"] == original["operation_id"]
    for argv in (("upgrade",), ("update", "apply", "--ref", "another-ref")):
        code, refused, message = run(*argv)
        assert code == 1 and not refused["ok"] and not refused["changes_applied"]
        assert "loopx update status" in refused["error"] and "loopx update status" in message
    assert len(launched) == 1 and operations.read_operation()["operation_id"] == original["operation_id"]


@pytest.fixture(params=[True, False], ids=["success", "failure"])
def worker_operation(tmp_path, monkeypatch, request):
    monkeypatch.setenv("LOOPX_UPDATE_STATE_DIR", str(tmp_path / "state"))
    # The real worker sets these variables directly; restore them after the test.
    for name in ("LOOPX_UPDATE_OPERATION_ID", "LOOPX_UPDATE_STATUS_PATH", "LOOPX_UPDATE_WORKER"):
        monkeypatch.setenv(name, "")
    operation_id = "d" * 32
    folder = operations.operation_root() / operation_id
    folder.mkdir()
    argv = ["--format", "json", "update", "apply"]
    operations.atomic_json(folder / "request.json", {"argv": argv, "installation_key": "test"})
    operations.atomic_json(folder / "status.json", {"operation_id": operation_id,
        "status": "running", "stage": "activate", "pid": os.getpid(), "updated_at": time.time()})
    payload = {"ok": request.param, "changes_applied": request.param,
        "message": "installation completed" if request.param else "activation failed"}

    def run_cli(actual_argv):
        assert actual_argv == argv
        print(json.dumps(payload))
        return 0 if payload["ok"] else 1

    monkeypatch.setattr("loopx.cli.main", run_cli)
    return operation_id, folder, payload


def test_worker_never_publishes_completion_without_result(worker_operation, monkeypatch):
    operation_id, folder, payload = worker_operation
    terminal = "succeeded" if payload["ok"] else "failed"
    atomic_json = operations.atomic_json
    observations = []

    def check_boundary():
        state = operations.read_operation(operation_id)
        observations.append(state["status"])
        if state["status"] in {"succeeded", "failed"}:
            assert state["status"] == terminal
            assert state["result"] == payload
            assert operations.observe(operation_id) == dict(payload,
                operation_id=operation_id, operation_status=terminal)
        else:
            assert state["status"] == "running"

    def write_and_observe(path, value):
        check_boundary()
        atomic_json(path, value)
        check_boundary()

    monkeypatch.setattr(operations, "atomic_json", write_and_observe)
    assert operations.worker(operation_id) == (0 if payload["ok"] else 1)
    assert observations == ["running", terminal, terminal, terminal]
    progress = json.loads((folder / "status.json").read_text())
    assert progress["status"] == terminal
    assert progress["stage"] == "activate"


def test_worker_result_survives_final_progress_write_failure(worker_operation, monkeypatch):
    operation_id, folder, payload = worker_operation
    atomic_json = operations.atomic_json

    def fail_progress(path, value):
        if path.name == "status.json":
            assert operations.read_operation(operation_id)["result"] == payload
            raise OSError("progress unavailable")
        atomic_json(path, value)

    monkeypatch.setattr(operations, "atomic_json", fail_progress)
    assert operations.worker(operation_id) == (0 if payload["ok"] else 1)
    assert json.loads((folder / "status.json").read_text())["status"] == "running"
    assert operations.observe(operation_id) == dict(payload, operation_id=operation_id,
        operation_status="succeeded" if payload["ok"] else "failed")


def test_worker_result_write_failure_cannot_advertise_completion(worker_operation, monkeypatch):
    operation_id, folder, _payload = worker_operation
    writes = []

    def fail_result(path, value):
        writes.append(path.name)
        assert path.name == "result.json"
        raise OSError("result unavailable")

    monkeypatch.setattr(operations, "atomic_json", fail_result)
    with pytest.raises(OSError, match="result unavailable"):
        operations.worker(operation_id)
    assert writes == ["result.json"]
    assert not (folder / "result.json").exists()
    assert json.loads((folder / "status.json").read_text())["status"] == "running"
    assert operations.read_operation(operation_id)["status"] == "running"


def test_real_detached_worker_finishes_after_its_observer_exits(tmp_path):
    own_root = Path(operations.__file__).resolve().parents[2]
    env = dict(os.environ, LOOPX_UPDATE_STATE_DIR=str(tmp_path / "state"),
        LOOPX_BIN_DIR=str(tmp_path / "bin"), LOOPX_USAGE_PING="0",
        PATH=str(own_root / "scripts") + os.pathsep + os.environ.get("PATH", ""))
    env.pop("LOOPX_RELEASE_ROOT", None)
    # An unsupported source checkout is a real negative update journey: the
    # owning CLI resolves it and records failure, without running an installer.
    command = [sys.executable, "-m", "loopx.cli", "--registry", str(tmp_path / "registry.json"),
        "--format", "json", "update", "apply", "--background", "--source", "--ref", "main"]
    started = subprocess.run(command, env=env, text=True, capture_output=True, timeout=30, check=True)
    operation_id = json.loads(started.stdout)["operation_id"]
    assert len(operation_id) == 32
    for _ in range(80):
        result = subprocess.run([sys.executable, "-m", "loopx.cli", "--format", "json",
            "update", "status", "--operation-id", operation_id], env=env, text=True, capture_output=True, timeout=15)
        payload = json.loads(result.stdout)
        if payload["status"] not in {"starting", "running"}:
            break
        time.sleep(.1)
    assert payload["status"] == "failed", payload
    assert payload["result"]["changes_applied"] is False
    assert payload["result"]["plan"]["apply_supported"] is False
    assert not (tmp_path / "bin" / "loopx").exists()


@pytest.mark.parametrize("command", ["update", "upgrade"])
@pytest.mark.parametrize("shadow_pythonpath", [False, True])
def test_detached_worker_keeps_its_installation_in_a_different_checkout(
    tmp_path, monkeypatch, command, shadow_pythonpath,
):
    """The requesting installation owns the worker, not the caller's workspace."""
    foreign = tmp_path / "another checkout"
    shadow = foreign / "loopx"
    shadow.mkdir(parents=True)
    imported = tmp_path / "foreign-imported"
    (shadow / "__init__.py").write_text(
        f"from pathlib import Path\nPath({str(imported)!r}).touch()\n"
        "raise RuntimeError('foreign installation must not run the update')\n"
    )
    monkeypatch.chdir(foreign)
    monkeypatch.setenv("LOOPX_UPDATE_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.setenv("LOOPX_BIN_DIR", str(tmp_path / "bin"))
    monkeypatch.delenv("LOOPX_RELEASE_ROOT", raising=False)
    # Exercise the real checkout's supported refusal, never an installed user's
    # archive/package-manager mutation. The worker still runs the owning CLI.
    own_root = Path(operations.__file__).resolve().parents[2]
    monkeypatch.setenv("PATH", str(own_root / "scripts") + os.pathsep + os.environ["PATH"])
    if shadow_pythonpath:
        monkeypatch.setenv("PYTHONPATH", str(foreign))
    else:
        monkeypatch.delenv("PYTHONPATH", raising=False)
    registry, runtime = tmp_path / "registry.json", tmp_path / "runtime"
    if command == "upgrade":
        registry, runtime = Path("registry.json"), Path("runtime")
    args = argparse.Namespace(command=command, runtime_root=str(runtime),
        timeout_seconds=30, repo=None, ref="main", archive_url=None,
        source=True, allow_downgrade=False)
    started = operations.start_or_observe(args, registry, registry_was_supplied=True)
    operation_id = started["operation_id"]
    for _ in range(100):
        state = operations.read_operation(operation_id)
        if imported.exists() or state["status"] not in {"starting", "running"}:
            break
        time.sleep(.1)
    assert not imported.exists(), "the detached process imported the foreign checkout"
    assert state["status"] == "failed", state
    assert state["result"]["changes_applied"] is False
    assert state["result"]["plan"]["apply_supported"] is False
    request = json.loads((operations.operation_root() / operation_id / "request.json").read_text())
    argv = request["argv"]
    assert argv[argv.index("--registry") + 1] == str(registry)
    assert argv[argv.index("--runtime-root") + 1] == str(runtime)


@pytest.mark.parametrize("switched", [True, False])
def test_material_failure_reports_an_observed_switch_but_never_invents_one(monkeypatch, switched):
    from loopx.self_update import execute_update_plan
    plan = build_update_plan(action="apply", doctor_payload=doctor_payload(), build_from_source=True)
    plan["source"]["resolved_revision"] = "1" * 40
    readback = {"install_freshness": {"manifest_source_git_commit": "1" * 40,
        "release_id": "new-release" if switched else "fixture"}}
    monkeypatch.setenv("LOOPX_PYTHON", sys.executable)
    monkeypatch.setattr("loopx.self_update.run_archive_installer", lambda *_a, **_kw: (
        subprocess.CompletedProcess([], 1, "", "host material failed"), {}))
    monkeypatch.setattr("loopx.self_update.subprocess.run", lambda *_a, **_kw:
        subprocess.CompletedProcess([], 0, json.dumps(readback), ""))
    monkeypatch.setattr("loopx.runtime_activation.restart_managed_loopx_services", lambda: [])
    result = execute_update_plan(plan)
    assert result["ok"] is False
    assert result["changes_applied"] is switched
    assert result["execution"]["activation_observed"] is switched


def test_windows_console_guard_runs_in_original_process_before_detaching(tmp_path, monkeypatch):
    from loopx.cli_commands import support_control_update as command
    archive = tmp_path / "loopx.exe"
    with zipfile.ZipFile(archive, "w") as output:
        output.writestr("__main__.py", "")
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(sys.modules["__main__"], "__loader__", zipimport.zipimporter(str(archive)))
    monkeypatch.delenv("LOOPX_UPDATE_WORKER", raising=False)
    monkeypatch.setattr(command, "build_update_plan", lambda **_kw: {
        "ok": False, "plan": {"apply_supported": False}, "error": "original_console_refusal"})
    def no_detach(*_args, **_kwargs):
        raise AssertionError("Detaching would hide the locked console from its existing guard")
    monkeypatch.setattr(operations, "start_or_observe", no_detach)
    parser = argparse.ArgumentParser()
    command.register_update_command(parser.add_subparsers(dest="command"), lambda _parser: None)
    args = parser.parse_args(["update", "apply", "--background"])
    args.runtime_root = None
    values = []
    code = command.handle_update_command(args, registry_path=tmp_path / "registry.json",
        registry_was_supplied=True, print_payload=lambda value, *_: values.append(value),
        output_format=lambda _: "json")
    assert code == 1
    assert values[0]["error"] == "original_console_refusal"


def test_non_tty_human_progress_is_throttled_deduplicated_and_readable():
    import io
    from loopx.cli_commands.support_control_update_progress import ProgressEmitter

    clock = [0.0]
    stream = io.StringIO()
    emitter = ProgressEmitter(json_output=False, stream=stream, is_tty=False, monotonic=lambda: clock[0])
    target = {"channel": "main", "revision": "f1b90897504c6f07f885a425aa99b4bd0d272c63", "version": "2.4.2", "distribution": "runtime"}
    total = 20 * 1024 * 1024

    emitter.emit({"operation_id": "8c7c53e1" + "0" * 24, "stage": "resolve", "status": "running", "elapsed_seconds": 0.1, "stalled": False})
    clock[0] = 1.0
    emitter.emit({"operation_id": "8c7c53e1" + "0" * 24, "stage": "target", "status": "running", "target": target, "elapsed_seconds": 1.0, "stalled": False})
    # Frequent download updates (1s apart) + duplicate unchanged byte tick should collapse into milestones / 10s cadence.
    for sec, mib in [(2.0, 1), (3.0, 2), (4.0, 2), (5.0, 3), (6.0, 4), (7.0, 5), (17.0, 6), (20.0, 20)]:
        clock[0] = sec
        emitter.emit({
            "operation_id": "8c7c53e1" + "0" * 24, "stage": "download", "status": "running",
            "target": target, "received": mib * 1024 * 1024, "total": total,
            "bytes_per_second": 512 * 1024, "elapsed_seconds": sec, "stalled": False,
        })
    # Silent stage heartbeats every 5s: emit once on enter, once on stalled flip, then calm 30s cadence.
    clock[0] = 21.0
    emitter.emit({"operation_id": "8c7c53e1" + "0" * 24, "stage": "copy", "status": "running", "elapsed_seconds": 21.0, "stalled": False})
    clock[0] = 26.0
    emitter.emit({"operation_id": "8c7c53e1" + "0" * 24, "stage": "copy", "status": "running", "elapsed_seconds": 26.0, "stalled": False})
    clock[0] = 31.0
    emitter.emit({"operation_id": "8c7c53e1" + "0" * 24, "stage": "copy", "status": "running", "elapsed_seconds": 31.0, "stalled": True})
    clock[0] = 36.0
    emitter.emit({"operation_id": "8c7c53e1" + "0" * 24, "stage": "copy", "status": "running", "elapsed_seconds": 36.0, "stalled": True})
    clock[0] = 62.0
    emitter.emit({"operation_id": "8c7c53e1" + "0" * 24, "stage": "copy", "status": "running", "elapsed_seconds": 62.0, "stalled": True})
    clock[0] = 65.0
    emitter.finish({"operation_id": "8c7c53e1" + "0" * 24, "stage": "copy", "status": "succeeded", "elapsed_seconds": 65.0, "stalled": False})

    lines = stream.getvalue().splitlines()
    assert lines[0] == "loopx update [8c7c53e1]"
    assert any("Resolving update source" in line for line in lines)
    assert any("Target loopx 2.4.2 (main @ f1b9089)" in line for line in lines)
    download_lines = [line for line in lines if "Downloading" in line]
    # 1 MiB (enter), 4 MiB (20% milestone), 6 MiB (>=10s elapsed), 20 MiB (100% complete)
    assert len(download_lines) == 4, download_lines
    assert all("MiB" in line and "bytes" not in line for line in download_lines)
    assert any("100%" in line for line in download_lines)
    copy_lines = [line for line in lines if "Installing release snapshot" in line]
    # enter (21s), stalled flip (31s), calm 30s heartbeat (62s); 26s and 36s suppressed
    assert len(copy_lines) == 3, copy_lines
    assert "no new progress for >=10s" in copy_lines[1]
    assert "Done succeeded (1m 05s)" in lines[-1]


def test_tty_human_progress_uses_inplace_bar_and_seals_on_stage_change():
    import io
    from loopx.cli_commands.support_control_update_progress import ProgressEmitter

    clock = [0.0]
    stream = io.StringIO()
    emitter = ProgressEmitter(json_output=False, stream=stream, is_tty=True, monotonic=lambda: clock[0])
    total = 10 * 1024 * 1024

    emitter.emit({"operation_id": "abcd1234" + "0" * 24, "stage": "download", "status": "running",
                  "received": 2 * 1024 * 1024, "total": total, "bytes_per_second": 1024 * 1024, "elapsed_seconds": 2.0})
    clock[0] = 0.1
    emitter.emit({"operation_id": "abcd1234" + "0" * 24, "stage": "download", "status": "running",
                  "received": 3 * 1024 * 1024, "total": total, "bytes_per_second": 1024 * 1024, "elapsed_seconds": 2.1})
    clock[0] = 0.5
    emitter.emit({"operation_id": "abcd1234" + "0" * 24, "stage": "download", "status": "running",
                  "received": 5 * 1024 * 1024, "total": total, "bytes_per_second": 1024 * 1024, "elapsed_seconds": 2.5})
    clock[0] = 1.0
    emitter.emit({"operation_id": "abcd1234" + "0" * 24, "stage": "verify", "status": "running", "elapsed_seconds": 3.0})
    emitter.finish({"operation_id": "abcd1234" + "0" * 24, "stage": "verify", "status": "succeeded", "elapsed_seconds": 4.0})

    raw = stream.getvalue()
    assert "\r\x1b[K" in raw
    assert "50%" in raw and "[" in raw and "1.0 MiB/s" in raw
    assert "30%" not in raw  # suppressed by 0.25s TTY refresh rate limit
    assert raw.endswith("\n")
    assert "Done succeeded (4.0s)" in raw


@pytest.mark.skipif(os.name != "posix", reason="requires a POSIX terminal")
def test_tty_progress_redraw_fits_the_actual_stderr_terminal(monkeypatch):
    import fcntl
    import pty
    import select
    import re
    import struct
    import termios

    from loopx.cli_commands.support_control_update_progress import ProgressEmitter

    monkeypatch.setenv("TERM", "xterm-256color")
    master, slave = pty.openpty()
    try:
        fcntl.ioctl(slave, termios.TIOCSWINSZ, struct.pack("HHHH", 24, 48, 0, 0))
        clock = [0.0]
        with os.fdopen(slave, "w", closefd=False) as stream:
            emitter = ProgressEmitter(stream=stream, monotonic=lambda: clock[0])
            for received in (4, 6):
                emitter.emit({
                    "stage": "download", "status": "running", "received": received * 1024 * 1024,
                    "total": 10 * 1024 * 1024, "bytes_per_second": 1024 * 1024,
                })
                clock[0] += 0.5
            emitter.emit({"stage": "verify", "status": "running"})
            emitter.finish({"stage": "verify", "status": "succeeded"})
        # A PTY can split even flushed output across reads. Frame it separately
        # so a missing final newline still fails the assertion below.
        os.write(slave, b"\0")
        output = bytearray()
        while not output.endswith(b"\0"):
            assert select.select([master], [], [], 2)[0], "terminal output timed out"
            chunk = os.read(master, 64)
            assert chunk, "terminal closed before the end marker"
            output.extend(chunk)
        raw = output[:-1].decode()
    finally:
        os.close(slave)
        os.close(master)

    frames = re.findall(r"\r\x1b\[K([^\r\n]+)", raw)
    assert len(frames) == 3
    assert all(len(frame) < 48 for frame in frames)
    assert "40%" in frames[0] and "60%" in frames[1]
    assert "Verifying" in frames[2] and raw.endswith("\r\n")


def test_json_progress_stream_throttles_and_omits_repeated_static_bloat():
    import io
    from loopx.cli_commands.support_control_update_progress import ProgressEmitter

    clock = [0.0]
    stream = io.StringIO()
    emitter = ProgressEmitter(json_output=True, stream=stream, monotonic=lambda: clock[0])
    target = {"channel": "main", "revision": "f1b90897504c6f07f885a425aa99b4bd0d272c63", "version": "2.4.2"}
    durations = {"resolve": 0.1, "download": 5.0}
    total = 10 * 1024 * 1024

    emitter.emit({"operation_id": "1" * 32, "stage": "target", "status": "running", "target": target,
                  "elapsed_seconds": 0.5, "last_progress_at": 100.0, "updated_at": 100.5, "stalled": False, "stage_durations": durations})
    # Rapid 1s ticks + 0.4s unchanged-byte duplicate should be throttled.
    for sec, mib in [(1.0, 1), (1.4, 1), (2.0, 1), (3.0, 2), (6.5, 3), (7.0, 10)]:
        clock[0] = sec
        emitter.emit({
            "operation_id": "1" * 32, "stage": "download", "status": "running", "target": target,
            "received": mib * 1024 * 1024, "total": total, "bytes_per_second": 200_000,
            "elapsed_seconds": sec, "last_progress_at": 100.0 + sec, "updated_at": 100.0 + sec,
            "stalled": False, "stage_durations": durations,
        })
    clock[0] = 8.0
    emitter.finish({
        "operation_id": "1" * 32, "stage": "download", "status": "succeeded", "target": target,
        "elapsed_seconds": 8.0, "last_progress_at": 108.0, "updated_at": 108.0,
        "stalled": False, "stage_durations": durations,
    })

    events = [json.loads(line) for line in stream.getvalue().splitlines()]
    # target (0s), download 10% (1s), download 20% milestone (3s), download 100% (7s), succeeded (8s)
    # Note: 1.4s duplicate, 2.0s unchanged, and 6.5s (3.5s after 3s, same 20% bucket) are all suppressed.
    assert len(events) == 5, events
    assert events[0]["target"] == target
    assert all("target" not in event for event in events[1:])
    assert all("stage_durations" not in event for event in events[:-1])
    assert events[-1]["stage_durations"] == durations
    assert events[1]["percent"] == 10.0 and events[3]["percent"] == 100.0


def test_detached_background_update_has_no_null_operation_stderr_spam(tmp_path):
    own_root = Path(operations.__file__).resolve().parents[2]
    env = dict(os.environ, LOOPX_UPDATE_STATE_DIR=str(tmp_path / "state"),
        LOOPX_BIN_DIR=str(tmp_path / "bin"), LOOPX_USAGE_PING="0",
        PATH=str(own_root / "scripts") + os.pathsep + os.environ.get("PATH", ""))
    env.pop("LOOPX_RELEASE_ROOT", None)
    command = [sys.executable, "-m", "loopx.cli", "--registry", str(tmp_path / "registry.json"),
        "--format", "json", "update", "apply", "--background", "--source", "--ref", "main"]
    started = subprocess.run(command, env=env, text=True, capture_output=True, timeout=30, check=True)
    assert started.stderr == ""
    assert len(json.loads(started.stdout)["operation_id"]) == 32


def test_read_operation_resolves_unique_short_prefix_and_rejects_ambiguous_or_invalid_ids(
    tmp_path, monkeypatch,
):
    monkeypatch.setenv("LOOPX_UPDATE_STATE_DIR", str(tmp_path / "state"))
    root = operations.operation_root()
    op_one = "9e6b4659" + "1" * 24
    op_two = "9e6b4659" + "2" * 24
    op_other = "deadbeef" + "3" * 24

    for op_id, stage in ((op_one, "copy"), (op_other, "verify")):
        folder = root / op_id
        folder.mkdir()
        operations.atomic_json(folder / "status.json", {
            "operation_id": op_id, "status": "succeeded", "stage": stage, "updated_at": time.time(),
        })
        operations.atomic_json(folder / "result.json", {"ok": True, "changes_applied": True})

    # An 8-char prefix copied from `loopx update [9e6b4659]` resolves uniquely.
    resolved = operations.read_operation(op_one[:8])
    assert resolved["ok"] is True
    assert resolved["status"] == "succeeded"
    assert resolved["operation_id"] == op_one

    # Non-matching valid-format prefix behaves like an unknown full id, even if a
    # non-canonical short-named directory exists in the update state root.
    bogus_short = root / "11223344"
    bogus_short.mkdir()
    operations.atomic_json(bogus_short / "status.json", {
        "operation_id": "11223344", "status": "succeeded", "stage": "copy", "updated_at": time.time(),
    })
    operations.atomic_json(bogus_short / "result.json", {"ok": True, "changes_applied": True})
    missing = operations.read_operation("11223344")
    assert missing == {"operation_id": "11223344", "status": "unavailable", "ok": False}

    # Symlinked directories matching a prefix are never resolved.
    (root / ("abcdef01" + "4" * 24)).symlink_to(root / op_other, target_is_directory=True)
    assert operations.read_operation("abcdef01")["status"] == "unavailable"

    # Two operations sharing an 8-char prefix fail closed until disambiguated.
    folder_two = root / op_two
    folder_two.mkdir()
    operations.atomic_json(folder_two / "status.json", {
        "operation_id": op_two, "status": "failed", "stage": "activate", "updated_at": time.time(),
    })
    operations.atomic_json(folder_two / "result.json", {"ok": False})
    with pytest.raises(ValueError, match="Ambiguous update operation id prefix"):
        operations.read_operation("9e6b4659")
    disambiguated = operations.read_operation(op_two[:9])
    assert disambiguated["operation_id"] == op_two and disambiguated["status"] == "failed"

    # Malformed, too-short, uppercase, or traversal inputs remain rejected.
    for bad in ("", "9e6b465", "9E6B4659", "../9e6b4659", "g" * 8, "a" * 33):
        with pytest.raises(ValueError, match="Invalid update operation id"):
            operations.read_operation(bad)
