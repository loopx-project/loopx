"""One upgrade intent covers installed surfaces without inventing success."""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import plistlib
import subprocess
import sys
from typing import Any
from unittest import mock

import pytest

from loopx.cli_commands.support_control_update import (
    handle_update_command,
    register_update_command,
)
from loopx.self_update import (
    UpdateAction,
    _installed_readback,
    render_update_plan_markdown,
)
from loopx.cli_commands.support_control_update_progress import UpdateProgress
from loopx.cli_commands.support_control_upgrade import (
    build_upgrade_plan,
    desktop_upgrade_plan,
    finish_upgrade,
    render_upgrade_markdown,
    _upgrade_desktop,
    _restart_app,
)


def test_app_restart_keeps_an_explicit_terminal_runtime_pin(monkeypatch):
    monkeypatch.setenv("LOOPX_BIN", "/synthetic/pinned/loopx")
    with mock.patch("loopx.cli_commands.support_control_upgrade.subprocess.run") as run:
        _restart_app(Path("/synthetic/LoopX.app"), "a" * 32, "main", 60)
    quit_command = run.call_args_list[0].args[0]
    launch_command = run.call_args_list[1].args[0]
    assert launch_command[:4] == ["/usr/bin/open", "-n", "-a", "/synthetic/LoopX.app"]
    assert quit_command[-1] == "/synthetic/LoopX.app"
    assert "/synthetic/LoopX.app" not in quit_command[2]
    assert (
        launch_command[launch_command.index("--env") + 1]
        == "LOOPX_BIN=/synthetic/pinned/loopx"
    )
    assert "--loopx-upgrade-channel=main" in launch_command


@pytest.mark.parametrize("timeout", [10, 1])
def test_app_restart_waits_for_native_quit_without_launching_on_timeout(tmp_path, monkeypatch, timeout):
    """Opt-in AppKit fixture: a real asynchronous Quit, no LoopX service."""
    import signal
    import subprocess
    import sys
    import time
    import uuid

    if sys.platform != "darwin" or os.environ.get("LOOPX_TEST_NATIVE_APP_RESTART") != "1":
        pytest.skip("requires an explicitly selected macOS native AppKit fixture")
    app = tmp_path / "RestartFixture.app"
    binary = app / "Contents/MacOS/fixture"
    binary.parent.mkdir(parents=True)
    ready = tmp_path / "ready"
    source = tmp_path / "fixture.swift"
    source.write_text('''import AppKit
final class Delegate: NSObject, NSApplicationDelegate {
    func applicationDidFinishLaunching(_ notification: Notification) {
        try! String(ProcessInfo.processInfo.processIdentifier).write(toFile: READY, atomically: true, encoding: .utf8)
    }
    func applicationShouldTerminate(_ sender: NSApplication) -> NSApplication.TerminateReply {
        DispatchQueue.main.asyncAfter(deadline: .now() + 2) {
            sender.reply(toApplicationShouldTerminate: true)
        }
        return .terminateLater
    }
}
let app = NSApplication.shared
let delegate = Delegate()
app.delegate = delegate
app.setActivationPolicy(.prohibited)
app.run()
'''.replace("READY", json.dumps(str(ready))))
    (app / "Contents/Info.plist").write_bytes(plistlib.dumps({
        "CFBundleIdentifier": "io.loopx.restart-fixture." + uuid.uuid4().hex,
        "CFBundleExecutable": "fixture", "CFBundlePackageType": "APPL"}))
    subprocess.run(["xcrun", "swiftc", str(source), "-o", str(binary), "-framework", "AppKit"],
                   check=True, capture_output=True, timeout=60)
    subprocess.run(["/usr/bin/open", "-n", "-a", str(app)], check=True, capture_output=True, timeout=10)
    pid = None
    try:
        deadline = time.monotonic() + 10
        while not ready.exists():
            assert time.monotonic() < deadline, "owned fixture never started"
            time.sleep(.02)
        pid = int(ready.read_text())

        def alive():
            try:
                os.kill(pid, 0)
                return True
            except ProcessLookupError:
                return False

        original_run, launches = subprocess.run, []

        def run(argv, **kwargs):
            if argv[:2] == ["/usr/bin/open", "-n"]:
                assert not alive(), "replacement launched while the original native App still owns the instance"
                launches.append(argv)
                return subprocess.CompletedProcess(argv, 0)
            return original_run(argv, **kwargs)

        monkeypatch.setattr("loopx.cli_commands.support_control_upgrade.subprocess.run", run)
        if timeout == 1:
            with pytest.raises(subprocess.TimeoutExpired):
                _restart_app(app, "a" * 32, "main", timeout)
            assert not launches
        else:
            _restart_app(app, "a" * 32, "main", timeout)
            assert len(launches) == 1 and not alive()
    finally:
        if pid is not None:
            try:
                os.kill(pid, signal.SIGTERM)  # Only this owned, isolated fixture.
            except ProcessLookupError:
                pass


@pytest.mark.parametrize("failure", [None, "signature", "timeout", "invalid"])
def test_native_preparation_keeps_existing_app_until_verified(monkeypatch, tmp_path, failure):
    import subprocess
    import threading

    app = app_fixture(tmp_path)
    info = plistlib.loads((app / "Contents/Info.plist").read_bytes())
    info.update(LoopXUpgradePreparation=1, CFBundleExecutable="loopx-control-plane")
    (app / "Contents/Info.plist").write_bytes(plistlib.dumps(info))
    module = "loopx.cli_commands.support_control_upgrade."
    directory = tmp_path / "receipts"
    directory.mkdir()
    monkeypatch.setattr(module + "_applications", lambda: (app,))
    monkeypatch.setattr(module + "_receipt_directory", lambda: directory)
    downloading, finish = threading.Event(), threading.Event()
    restarted, outcomes = [], []

    def prepare(argv, **_kwargs):
        assert argv[0] == str(app / "Contents/MacOS/loopx-control-plane")
        assert "--loopx-upgrade-prepare" in argv
        downloading.set()
        assert finish.wait(3)
        if failure == "timeout":
            raise subprocess.TimeoutExpired(argv, 1)
        body = {"ok": True, "channel": "main", "target": "0.0.0-main.2.1"}
        if failure == "signature":
            body = {"ok": False, "code": "update_signature_invalid"}
        if failure == "invalid":
            body = []
        return subprocess.CompletedProcess(argv, int(failure == "signature"), json.dumps(body))

    def restart(_app, request_id, channel, _timeout, *, target):
        restarted.append(target)
        (directory / f"{request_id}.json").write_text(json.dumps({
            "request_id": request_id, "channel": channel, "app_version": target,
            "bundled_source_revision": "a" * 40, "phase": "ready",
            "update_checked": True, "pid": os.getpid(),
            "runtime_identity": {"source_revision": "b" * 40}}))

    def execute():
        try:
            outcomes.append(_upgrade_desktop(desktop_upgrade_plan(None), 5))
        except subprocess.TimeoutExpired:
            outcomes.append("timeout")

    monkeypatch.setattr(module + "subprocess.run", prepare)
    monkeypatch.setattr(module + "_restart_app", restart)
    worker = threading.Thread(target=execute)
    worker.start()
    try:
        assert downloading.wait(3)
        assert not restarted, "network preparation must not close the usable App"
    finally:
        finish.set()
        worker.join(5)
    assert not worker.is_alive()
    if failure:
        assert not restarted
        if failure == "timeout":
            assert outcomes[0] == "timeout"
        else:
            assert outcomes[0]["ok"] is False
    else:
        assert restarted == ["0.0.0-main.2.1"]
        assert outcomes[0]["ok"] is True
    assert not list(directory.iterdir())


def test_protected_app_retains_native_authorization_path(monkeypatch, tmp_path):
    app = app_fixture(tmp_path)
    info = plistlib.loads((app / "Contents/Info.plist").read_bytes())
    info["LoopXUpgradePreparation"] = 1
    (app / "Contents/Info.plist").write_bytes(plistlib.dumps(info))
    monkeypatch.setattr("loopx.cli_commands.support_control_upgrade._applications", lambda: (app,))
    monkeypatch.setattr("loopx.cli_commands.support_control_upgrade.os.access", lambda *_: False)
    assert desktop_upgrade_plan("main")["preparation_supported"] is False


def test_upgrade_never_restarts_the_app_while_service_activation_is_deferred():
    payload = {"ok": False, "changes_applied": True,
               "execution": {"install_returncode": 0, "doctor_returncode": 0, "activation_pending": True},
               "desktop_upgrade": {"status": "planned"}}
    with mock.patch("loopx.cli_commands.support_control_upgrade._upgrade_desktop") as upgrade:
        result = finish_upgrade(payload, timeout_seconds=10)
    upgrade.assert_not_called()
    assert not result["ok"] and not result["upgrade_complete"]
    assert result["desktop_upgrade"]["status"] == "skipped_service_activation_pending"


def app_fixture(tmp_path: Path, version: str = "0.0.0-main.2.1") -> Path:
    app = tmp_path / "LoopX.app"
    runtime = app / "Contents/Resources/runtime"
    runtime.mkdir(parents=True)
    (app / "Contents/Info.plist").write_bytes(
        plistlib.dumps(
            {
                "CFBundleIdentifier": "io.loopx.control-plane",
                "CFBundleShortVersionString": version,
            }
        )
    )
    (runtime / "identity.json").write_text(
        json.dumps(
            {
                "schema_version": "desktop_runtime_bundle_v1",
                "source_revision": "a" * 40,
            }
        )
    )
    return app


def snapshot_doctor(ref: str = "main") -> dict:
    return {
        "package": {
            "install_kind": "release_snapshot",
            "release_root": "/synthetic/releases/test",
        },
        "install_freshness": {
            "manifest_source_repo": "loopx-project/loopx",
            "manifest_source_ref": ref,
            "manifest_source_git_commit": "a" * 40,
        },
    }


def test_upgrade_preserves_archive_channel_and_never_installs_an_absent_app(
    monkeypatch,
):
    monkeypatch.setattr("loopx.cli_commands.support_control_upgrade._applications", lambda: ())
    monkeypatch.delenv("LOOPX_REF", raising=False)
    monkeypatch.delenv("LOOPX_REPO", raising=False)
    for ref in ("main", "stable", "a" * 40):
        result = build_upgrade_plan(
            doctor_payload=snapshot_doctor(ref), action=UpdateAction.PLAN
        )
        assert result["source"]["ref"] == ref
        assert result["desktop_upgrade"]["status"] == "not_installed"
        assert result["changes_applied"] is False


def test_package_manager_ref_override_is_rejected_before_mutation(monkeypatch):
    monkeypatch.setattr("loopx.cli_commands.support_control_upgrade._applications", lambda: ())
    doctor = {
        "package": {
            "install_kind": "python_distribution",
            "python_distribution": {"installer": "pip"},
        }
    }
    result = build_upgrade_plan(doctor_payload=doctor, ref="main")
    assert result["ok"] is False
    assert result["plan"]["apply_supported"] is False
    assert result["changes_applied"] is False


def test_multiple_apps_block_the_whole_plan_before_cli_mutation(monkeypatch, tmp_path):
    first = app_fixture(tmp_path / "system")
    second = app_fixture(tmp_path / "user")
    monkeypatch.setattr("loopx.cli_commands.support_control_upgrade._applications", lambda: (first, second))
    result = build_upgrade_plan(doctor_payload=snapshot_doctor())
    assert result["desktop_upgrade"]["status"] == "ambiguous_installation"
    assert result["plan"]["apply_supported"] is False


@pytest.mark.parametrize(
    "command,expected", [("update", UpdateAction.PLAN), ("upgrade", UpdateAction.APPLY)]
)
def test_bare_upgrade_applies_while_bare_update_stays_read_only(
    monkeypatch, tmp_path, command, expected
):
    monkeypatch.setenv("LOOPX_UPDATE_WORKER", "1")
    parser = argparse.ArgumentParser()
    register_update_command(parser.add_subparsers(dest="command"), lambda _parser: None)
    args = parser.parse_args([command])
    args.runtime_root = None
    seen = []

    def plan(**kwargs):
        seen.append(kwargs["action"])
        return {"ok": True, "plan": {"apply_supported": False}}

    monkeypatch.setattr("loopx.cli_commands.support_control_upgrade.build_upgrade_plan", plan)
    monkeypatch.setattr(
        "loopx.cli_commands.support_control_update.build_update_plan", plan
    )
    handle_update_command(
        args,
        registry_path=tmp_path / "registry.json",
        registry_was_supplied=False,
        print_payload=lambda *_args: None,
        output_format=lambda _args: "json",
    )
    assert seen == [expected]


def test_app_success_requires_a_matching_request_and_native_service_readback(
    monkeypatch, tmp_path
):
    app = app_fixture(tmp_path)
    directory = tmp_path / "receipts"
    directory.mkdir()
    monkeypatch.setattr("loopx.cli_commands.support_control_upgrade._applications", lambda: (app,))
    monkeypatch.setattr("loopx.cli_commands.support_control_upgrade._receipt_directory", lambda: directory)
    plan = desktop_upgrade_plan(None)

    def restart(_app, request_id, channel, _timeout):
        (directory / f"{request_id}.json").write_text(
            json.dumps(
                {
                    "request_id": request_id,
                    "channel": channel,
                    "app_version": "0.0.0-main.2.1",
                    "bundled_source_revision": "a" * 40,
                    "phase": "ready",
                    "update_checked": True,
                    "pid": os.getpid(),
                    "runtime_identity": {
                        "schema_version": "loopx_runtime_identity_v1",
                        "source_revision": "b" * 40,
                    },
                }
            )
        )

    monkeypatch.setattr("loopx.cli_commands.support_control_upgrade._restart_app", restart)
    result = _upgrade_desktop(plan, 1)
    assert result["ok"] is True
    # A selected CLI may be newer than the bundled Core; equality is not required.
    assert result["readback"]["runtime_identity"]["source_revision"] == "b" * 40
    assert list(directory.iterdir()) == []


@pytest.mark.parametrize(
    "patch",
    [
        {"request_id": "stale"},
        {"channel": "stable"},
        {"app_version": "0.0.0-main.1.1"},
        {"bundled_source_revision": "c" * 40},
        {"update_checked": False},
        {"runtime_identity": None},
    ],
)
def test_unknown_or_stale_app_readback_never_certifies_success(
    monkeypatch, tmp_path, patch
):
    app = app_fixture(tmp_path)
    directory = tmp_path / "receipts"
    directory.mkdir()
    monkeypatch.setattr("loopx.cli_commands.support_control_upgrade._applications", lambda: (app,))
    monkeypatch.setattr("loopx.cli_commands.support_control_upgrade._receipt_directory", lambda: directory)

    def restart(_app, request_id, channel, _timeout):
        (directory / f"{request_id}.json").write_text(
            json.dumps(
                {
                    "request_id": request_id,
                    "channel": channel,
                    "app_version": "0.0.0-main.2.1",
                    "bundled_source_revision": "a" * 40,
                    "phase": "ready",
                    "update_checked": True,
                    "pid": os.getpid(),
                    "runtime_identity": {"source_revision": "b" * 40},
                    **patch,
                }
            )
        )

    monkeypatch.setattr("loopx.cli_commands.support_control_upgrade._restart_app", restart)
    result = _upgrade_desktop(desktop_upgrade_plan(None), 0.01)
    assert result["ok"] is False
    assert result["status"] == "readback_timeout"


def test_app_failure_preserves_cli_success_as_partial_result(monkeypatch):
    monkeypatch.setattr(
        "loopx.cli_commands.support_control_upgrade._upgrade_desktop",
        lambda *_args: {
            "ok": False,
            "status": "failed",
            "changes_applied": False,
        },
    )
    result = finish_upgrade(
        {
            "ok": True,
            "changes_applied": True,
            "upgrade_complete": True,
            "execution": {"installed_runtime_identity": {"package_version": "1.0.0"}},
            "desktop_upgrade": {"status": "planned"},
        },
        timeout_seconds=1,
    )
    assert result["ok"] is False
    assert result["upgrade_complete"] is False
    assert result["changes_applied"] is True


@pytest.mark.parametrize("prompt_status", ["current", "discovery_failed", "review_required"])
def test_cli_only_completion_includes_prompt_adoption(prompt_status):
    complete = prompt_status == "current"
    recovery = {"kind": "apply_host_prompt_updates", "requires_explicit_approval": True}
    result = finish_upgrade(
        {
            "ok": True,
            "changes_applied": True,
            "upgrade_complete": complete,
            "execution": {"installed_runtime_identity": {"package_version": "2.0.0"}},
            "automation_prompt_upgrade": {"status": prompt_status},
            "desktop_upgrade": {"status": "not_installed"},
            "recommended_action": "Review pending prompts through the App API.",
            "next_action": recovery,
        },
        timeout_seconds=1,
    )
    assert result["ok"] is complete
    assert result["upgrade_complete"] is complete
    assert result["changes_applied"] is True
    assert result["automation_prompt_upgrade"]["status"] == prompt_status
    assert result["recommended_action"] == "Review pending prompts through the App API."
    assert result["next_action"] == recovery


def test_cli_only_missing_identity_never_certifies_success():
    result = finish_upgrade(
        {
            "ok": True,
            "upgrade_complete": True,
            "changes_applied": True,
            "desktop_upgrade": {"status": "not_installed"},
        },
        timeout_seconds=1,
    )
    assert result["ok"] is False
    assert result["upgrade_complete"] is False
    assert result["changes_applied"] is True
    assert "runtime identity" in result["recommended_action"]


def test_cli_only_discovery_failure_exit_render_and_recovery(monkeypatch, tmp_path):
    monkeypatch.setenv("LOOPX_UPDATE_WORKER", "1")
    home = tmp_path / "codex"
    database = home / "sqlite/codex-dev.db"
    database.parent.mkdir(parents=True)
    database.write_bytes(b"not a SQLite database")
    monkeypatch.setenv("CODEX_HOME", str(home))
    monkeypatch.setattr(
        "loopx.cli_commands.support_control_upgrade.build_upgrade_plan",
        lambda **_kwargs: {
            "ok": True,
            "execute_requested": True,
            "plan": {"apply_supported": True},
            "desktop_upgrade": {"status": "not_installed"},
        },
    )
    monkeypatch.setattr(
        "loopx.cli_commands.support_control_update.execute_update_plan",
        lambda payload, **_kwargs: {
            **payload,
            "ok": True,
            "changes_applied": True,
            "execution": {"installed_runtime_identity": {"package_version": "2.0.0"}},
        },
    )
    parser = argparse.ArgumentParser()
    register_update_command(parser.add_subparsers(dest="command"), lambda _parser: None)
    args = parser.parse_args(["upgrade"])
    args.runtime_root = str(tmp_path / "runtime")
    outputs = []

    def run():
        return handle_update_command(
            args,
            registry_path=tmp_path / "registry.json",
            registry_was_supplied=True,
            print_payload=lambda payload, _format, renderer: outputs.append(
                (payload, renderer(payload))
            ),
            output_format=lambda _args: "json",
        )

    assert run() == 1
    failed, text = outputs[-1]
    assert failed["upgrade_complete"] is False
    assert failed["changes_applied"] is True
    assert failed["automation_prompt_upgrade"]["status"] == "discovery_failed"
    assert text.startswith("LoopX upgrade incomplete.")
    assert failed["recommended_action"] in text
    assert render_upgrade_markdown(failed) == text
    # Repair only the synthetic discovery source, then retry the same command.
    database.unlink()
    assert run() == 0
    recovered, text = outputs[-1]
    assert recovered["upgrade_complete"] is True
    assert text.startswith("LoopX upgrade completed.")


def test_unchanged_verified_package_keeps_prompt_recovery_available(tmp_path, monkeypatch):
    from loopx.control_plane.heartbeat import installed_prompt_update

    monkeypatch.setenv("CODEX_HOME", str(tmp_path / "codex"))
    monkeypatch.setattr(installed_prompt_update, "snapshot",
        lambda **_kwargs: {"ok": True, "status": "current", "entries": []})
    runtime = {"ok": False, "changes_applied": False, "execution": {
        "package_identity_verified": True, "install_returncode": 0, "doctor_returncode": 0,
        "extension_doctor_returncode": 1,
    }}
    result = installed_prompt_update.update_with_prompts(
        {}, registry=tmp_path / "registry.json", runtime_root=None, timeout_seconds=1,
        runtime_update=lambda *_args, **_kwargs: dict(runtime),
    )
    assert result["automation_prompt_upgrade"] == {"ok": True, "status": "current"}
    assert result["upgrade_complete"] is False


def test_upgrade_reports_unbuilt_selected_workbench_and_recovers(monkeypatch, tmp_path):
    """Exercise command exit, machine result and human readback against an explicit directory."""
    monkeypatch.setenv("LOOPX_UPDATE_WORKER", "1")
    app = tmp_path / "chosen-app"
    monkeypatch.setenv("LOOPX_WORKBENCH_DIR", str(app))
    monkeypatch.setenv("CODEX_HOME", str(tmp_path / "home"))
    monkeypatch.setattr(
        "loopx.cli_commands.support_control_upgrade.build_upgrade_plan",
        lambda **_kwargs: {
            "ok": True, "execute_requested": True, "plan": {"apply_supported": True},
            "desktop_upgrade": {"status": "planned"},
        },
    )
    monkeypatch.setattr(
        "loopx.cli_commands.support_control_update.execute_update_plan",
        lambda payload, **_kwargs: {
            **payload, "ok": True, "changes_applied": True,
            "execution": {"installed_runtime_identity": {"package_version": "2.0.0"}},
        },
    )
    monkeypatch.setattr(
        "loopx.cli_commands.support_control_upgrade._upgrade_desktop",
        lambda *_: {"ok": True, "status": "ready", "readback": {"app_version": "2.0.0"}},
    )
    parser = argparse.ArgumentParser()
    register_update_command(parser.add_subparsers(dest="command"), lambda _parser: None)
    args = parser.parse_args(["upgrade"])
    args.runtime_root = str(tmp_path / "runtime")
    outputs = []

    def run():
        return handle_update_command(
            args, registry_path=tmp_path / "registry.json", registry_was_supplied=True,
            print_payload=lambda payload, _format, render: outputs.append((payload, render(payload))),
            output_format=lambda _: "json",
        )

    assert run() == 1
    failed, text = outputs[-1]
    assert failed["ok"] is failed["upgrade_complete"] is False
    assert failed["desktop_upgrade"]["ok"] is failed["changes_applied"] is True
    assert failed["workbench_upgrade"]["status"] == "explicit_unbuilt"
    assert failed["next_action"]["requires_explicit_approval"] is True
    assert "Workbench" in failed["recommended_action"] and failed["recommended_action"] in text
    assert text.startswith("LoopX upgrade incomplete.") and "explicit_unbuilt" in text
    assert not app.exists()
    _make_built_workbench(app)
    assert run() == 0
    success, text = outputs[-1]
    assert success["ok"] is success["upgrade_complete"] is True
    assert text.startswith("LoopX upgrade completed.") and "explicit_ready" in text


@pytest.mark.parametrize("pending_prompt", [True, False])
@pytest.mark.parametrize("app_ready", [True, False])
def test_workbench_sync_error_preserves_other_recovery_and_redacts_details(pending_prompt, app_ready):
    pending = {"kind": "apply_host_prompt_updates", "requires_explicit_approval": True}
    with mock.patch("loopx.cli_commands.support_control_upgrade._sync_workbench_for_upgrade",
                    side_effect=OSError("private fixture detail")), mock.patch(
        "loopx.cli_commands.support_control_upgrade._upgrade_desktop",
        return_value={"ok": app_ready, "status": "ready" if app_ready else "failed",
                      "readback": {"app_version": "2.0.0"}},
    ):
        result = finish_upgrade({
            "ok": True, "execute_requested": True, "upgrade_complete": not pending_prompt,
            "execution": {"installed_runtime_identity": {"package_version": "2.0.0"}},
            "desktop_upgrade": {"status": "planned"},
            **({"next_action": pending, "recommended_action": "Review pending prompts."} if pending_prompt else {}),
        }, timeout_seconds=5)
    assert result["ok"] is result["upgrade_complete"] is False
    assert result["workbench_upgrade"]["reason"] == "OSError"
    text = render_upgrade_markdown(result)
    assert "Workbench" in text and "private fixture detail" not in text
    if pending_prompt:
        assert result["next_action"] == pending and "Review pending prompts." in text
    else:
        assert result["next_action"]["kind"] == "review_or_rollback"


def test_failed_cli_does_not_restart_the_app(monkeypatch):
    with mock.patch("loopx.cli_commands.support_control_upgrade._upgrade_desktop") as restart:
        result = finish_upgrade(
            {"ok": False, "desktop_upgrade": {"status": "planned"}}, timeout_seconds=1
        )
    restart.assert_not_called()
    assert result["desktop_upgrade"]["status"] == "skipped_runtime_update_failed"


def test_human_progress_stays_on_stderr_and_explicit_disable_is_quiet(capsys):
    progress = UpdateProgress(True)
    progress.report("Installing CLI and building workspace resources")
    progress.stop()
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "Installing CLI" in captured.err
    progress = UpdateProgress(False)
    progress.report("Checking")
    progress.stop()
    assert capsys.readouterr().err == ""


def test_post_install_identity_is_separate_from_the_pre_update_plan():
    result = mock.Mock(
        stdout=json.dumps(
            {
                "service_runtime_identity": {
                    "package_version": "1.2.0",
                    "source_revision": "b" * 40,
                }
            }
        )
    )
    identity = _installed_readback(result)
    text = render_update_plan_markdown(
        {
            "execute_requested": True,
            "execution": {"installed_runtime_identity": identity},
        }
    )
    assert text.index("## Installed CLI Readback") < text.index(
        "## Plan (before execution)"
    )
    assert "b" * 40 in text


def _make_built_workbench(app_dir: Path) -> None:
    (app_dir / "packages/daemon/dist").mkdir(parents=True, exist_ok=True)
    (app_dir / "packages/web/dist").mkdir(parents=True, exist_ok=True)
    (app_dir / "node_modules").mkdir(parents=True, exist_ok=True)
    (app_dir / "packages/daemon/package.json").write_text("{}", encoding="utf-8")
    (app_dir / "packages/daemon/dist/index.js").write_text("", encoding="utf-8")
    (app_dir / "packages/daemon/dist/workbench-lifecycle.js").write_text("", encoding="utf-8")
    (app_dir / "packages/web/dist/index.html").write_text("", encoding="utf-8")


def test_upgrade_syncs_workbench_using_pinned_sha_and_respects_bundled_and_local_edits(
    tmp_path: Path, monkeypatch
):
    from loopx.cli_commands import support_control_upgrade as upgrade_mod

    revision = "a" * 40
    monkeypatch.delenv("LOOPX_WORKBENCH_DIR", raising=False)
    monkeypatch.setenv("LOOPX_RELEASES_DIR", str(tmp_path / "releases"))
    monkeypatch.setenv("LOOPX_WORKBENCH_HOME", str(tmp_path / "wb-home"))

    # 1. Release already ships built apps/workbench -> bundled no-op.
    bundled_release = tmp_path / "releases/20261208T000000Z"
    _make_built_workbench(bundled_release / "apps/workbench")
    payload = {
        "execution": {
            "installed_runtime_identity": {
                "package_version": "2.4.2",
                "release_id": "20261208T000000Z",
                "source_revision": revision,
            }
        },
        "source": {"repo": "loopx-project/loopx"},
    }
    res_bundled = upgrade_mod._sync_workbench_for_upgrade(payload, timeout_seconds=30)
    assert res_bundled["ok"] is True and res_bundled["status"] == "bundled"

    # 2. Prebuilt CLI snapshot without bundled Workbench -> downloads exact pinned SHA install.sh and builds.
    payload["execution"]["installed_runtime_identity"]["release_id"] = "20261208T000001Z"
    (tmp_path / "releases/20261208T000001Z").mkdir(parents=True)
    seen = {}

    def fake_read_update_bytes(url, *, timeout):
        seen["url"] = url
        seen["timeout"] = timeout
        return b"#!/usr/bin/env bash\nexit 0\n"

    def fake_run(cmd, **kwargs):
        if cmd[0] == "git":
            return subprocess.CompletedProcess(cmd, 0, revision, "")
        raise AssertionError(f"unexpected subprocess.run command: {cmd}")

    def fake_installer(cmd, *, env, timeout_seconds, progress):
        seen["cmd"] = cmd
        seen["env_ref"] = env["LOOPX_WORKBENCH_REF"]
        seen["installer_timeout"] = timeout_seconds
        assert env["LOOPX_WORKBENCH_RELEASE_BUILD"] == "1"
        workbench = tmp_path / "wb-home/apps/workbench"
        _make_built_workbench(workbench)
        (tmp_path / "wb-home/.git").mkdir()
        (workbench / "node_modules/.loopx-web-inputs.json").write_text("[]")
        return 0

    monkeypatch.setattr(upgrade_mod, "read_update_bytes", fake_read_update_bytes)
    monkeypatch.setattr(upgrade_mod.subprocess, "run", fake_run)
    monkeypatch.setattr(upgrade_mod, "_run_workbench_installer", fake_installer)
    monkeypatch.setattr(upgrade_mod.shutil, "which", lambda name: f"/usr/bin/{name}")
    res_updated = upgrade_mod._sync_workbench_for_upgrade(payload, timeout_seconds=30)
    assert res_updated["ok"] is True and res_updated["status"] == "updated"
    assert seen["url"] == f"https://raw.githubusercontent.com/loopx-project/loopx/{revision}/apps/workbench/install.sh"
    assert seen["env_ref"] == revision
    assert seen["timeout"] == 30
    assert seen["installer_timeout"] == 30
    assert "--no-service" in seen["cmd"]

    # 3. Explicit LOOPX_WORKBENCH_DIR is never overwritten.
    explicit_dir = tmp_path / "custom-wb"
    _make_built_workbench(explicit_dir)
    monkeypatch.setenv("LOOPX_WORKBENCH_DIR", str(explicit_dir))
    res_explicit = upgrade_mod._sync_workbench_for_upgrade(payload, timeout_seconds=30)
    assert res_explicit["ok"] is True and res_explicit["status"] == "explicit_ready"


def test_a_failed_standalone_build_cannot_become_current_by_advancing_git(tmp_path, monkeypatch):
    from loopx.cli_commands import support_control_upgrade as upgrade

    home = tmp_path / "checkout"
    app_dir = home / "apps/workbench"
    _make_built_workbench(app_dir)
    monkeypatch.delenv("LOOPX_WORKBENCH_DIR", raising=False)
    monkeypatch.setenv("LOOPX_WORKBENCH_HOME", str(home))
    monkeypatch.setenv("LOOPX_RELEASES_DIR", str(tmp_path / "releases"))
    monkeypatch.setattr(upgrade.shutil, "which", lambda tool: tool)
    (home / ".gitignore").write_text("node_modules/\ndist/\n")
    shared = home / "shared.ts"
    shared.write_text("old")
    web = app_dir / "packages/web/dist/index.html"
    web.write_text("old web")

    def git(*args):
        return subprocess.check_output(["git", "-C", str(home), *args], text=True).strip()

    git("init", "-q")
    git("config", "user.name", "Build Test")
    git("config", "user.email", "test@example.invalid")
    git("config", "commit.gpgSign", "false")
    git("add", "--", ".gitignore", "shared.ts", "apps/workbench/packages/daemon/package.json")
    git("commit", "-qm", "original")
    old = git("rev-parse", "HEAD")
    shared.write_text("new")
    git("commit", "-qam", "next")
    revision = git("rev-parse", "HEAD")
    git("checkout", "--detach", "-q", old)
    attempts = []
    def installer(url, **kwargs):
        attempts.append(url)
        script = """set -eu
cd "$LOOPX_WORKBENCH_HOME"
git checkout --detach -q "$LOOPX_WORKBENCH_REF"
echo "$LOOPX_WORKBENCH_REF" > .git/loopx-workbench-installed-revision
"""
        if len(attempts) == 1:
            return (script + "exit 1\n").encode()
        return (script + """cd apps/workbench
echo '["shared.ts"]' > node_modules/.loopx-web-inputs.json
echo module > node_modules/runtime.js
echo web > packages/web/dist/index.html
echo daemon > packages/daemon/dist/index.js
""").encode()
    monkeypatch.setattr(upgrade, "read_update_bytes", installer)
    payload = {"execution": {"installed_runtime_identity": {"source_revision": revision}}}

    def sync():
        return upgrade._sync_workbench_for_upgrade(payload, timeout_seconds=15)

    assert not sync()["ok"]
    assert git("rev-parse", "HEAD") == revision and web.read_text() == "old web"
    note = home / "retry.txt"
    note.write_text("keep this")
    monkeypatch.setattr(upgrade, "_upgrade_desktop", lambda *_: {"ok": True, "status": "ready"})

    def finish():
        return upgrade.finish_upgrade(
            {**payload, "ok": True, "desktop_upgrade": {"status": "planned"}}, timeout_seconds=15,
        )

    blocked = finish()
    assert blocked["workbench_upgrade"]["status"] == "preserved_local_edits"
    assert blocked["ok"] is blocked["upgrade_complete"] is False
    assert "Workbench" in blocked["recommended_action"]
    assert len(attempts) == 1 and note.read_text() == "keep this" and web.read_text() == "old web"
    note.unlink()
    assert sync()["status"] == "updated"
    assert web.read_text().strip() == "web"
    assert sync()["status"] == "current" and len(attempts) == 2
    for output in (web, app_dir / "node_modules/runtime.js", app_dir / "packages/daemon/dist/index.js"):
        output.write_text("stale")
        assert sync()["status"] == "updated"
        assert sync()["status"] == "current"
    assert len(attempts) == 5
    note.write_text("unrelated")
    assert finish()["upgrade_complete"] is True
    assert note.read_text() == "unrelated" and len(attempts) == 5
    shared.write_text("local edits")
    blocked = finish()
    assert blocked["workbench_upgrade"]["status"] == "preserved_local_edits"
    assert blocked["upgrade_complete"] is False
    assert len(attempts) == 5 and shared.read_text() == "local edits"


def test_workbench_installer_streams_sanitized_stages_and_enforces_timeout(tmp_path: Path):
    import time
    from loopx.cli_commands import support_control_upgrade as upgrade_mod

    script = tmp_path / "install.sh"
    secret_path = str(tmp_path / "private-home" / ".env")
    script.write_text(
        "\n".join([
            "#!/usr/bin/env bash",
            "echo '==> Checking what LoopX Workbench needs'",
            f"echo '==> Getting abcdef0 from https://github.com/loopx-project/loopx.git into {tmp_path}/private-home'",
            "echo '==> Installing dependencies and building'",
            "echo 'added 120 packages in 3s'",
            "echo '> @loopx/workbench-web build'",
            "echo '> @loopx/workbench-daemon build'",
            f"echo '==> Settings in {secret_path}'",
        ]) + "\n",
        encoding="utf-8",
    )
    stages: list[str] = []
    code = upgrade_mod._run_workbench_installer(
        ["bash", str(script)],
        env=dict(os.environ),
        timeout_seconds=15,
        progress=stages.append,
    )
    assert code == 0
    assert stages == [
        "Checking LoopX Workbench prerequisites",
        "Fetching LoopX Workbench source",
        "Installing LoopX Workbench dependencies",
        "Building LoopX Workbench",
        "Finalizing LoopX Workbench configuration",
    ]
    assert all("private-home" not in stage and ".env" not in stage for stage in stages)

    slow_script = tmp_path / "slow.sh"
    slow_script.write_text("#!/usr/bin/env bash\nsleep 10\n", encoding="utf-8")
    with pytest.raises(subprocess.TimeoutExpired):
        upgrade_mod._run_workbench_installer(
            ["bash", str(slow_script)],
            env=dict(os.environ),
            timeout_seconds=1,
            progress=lambda _stage: None,
        )

    # If the progress callback raises (e.g., disk full while writing status.json),
    # the installer subprocess must be terminated and reaped before returning so it
    # cannot continue mutating files after the upgrade fails.
    marker = tmp_path / "should-not-be-written.txt"
    callback_script = tmp_path / "callback-fail.sh"
    callback_script.write_text(
        "\n".join([
            "#!/usr/bin/env bash",
            "echo '==> Installing dependencies and building'",
            "sleep 0.4",
            f"echo written > '{marker}'",
        ]) + "\n",
        encoding="utf-8",
    )

    def fail_on_install(stage: str) -> None:
        if stage == "Installing LoopX Workbench dependencies":
            raise OSError("disk full")

    with pytest.raises(OSError, match="disk full"):
        upgrade_mod._run_workbench_installer(
            ["bash", str(callback_script)],
            env=dict(os.environ),
            timeout_seconds=15,
            progress=fail_on_install,
        )
    time.sleep(0.6)
    assert not marker.exists()


@pytest.mark.skipif(os.name == "nt", reason="POSIX separate-session stdout writer test")
@pytest.mark.parametrize("separate_session", [False, True])
def test_workbench_installer_timeout_bounds_read_with_same_group_and_detached_stdout_writer(
    tmp_path: Path, separate_session: bool
):
    import signal
    import sys
    import time
    from loopx.cli_commands import support_control_upgrade as upgrade_mod

    child_pid_file = tmp_path / f"child-{separate_session}.pid"
    launcher = tmp_path / f"launcher-{separate_session}.py"
    launcher.write_text(
        "\n".join([
            "import pathlib, subprocess, sys",
            "print('==> Installing dependencies and building', flush=True)",
            "child = subprocess.Popen(",
            "    [sys.executable, '-c', 'import time; time.sleep(6)'],",
            "    stdin=subprocess.DEVNULL,",
            f"    start_new_session={separate_session!r},",
            ")",
            f"pathlib.Path({str(child_pid_file)!r}).write_text(str(child.pid), encoding='utf-8')",
            "raise SystemExit(child.wait())",
        ]) + "\n",
        encoding="utf-8",
    )

    stages: list[str] = []
    started = time.monotonic()
    with pytest.raises(subprocess.TimeoutExpired):
        upgrade_mod._run_workbench_installer(
            [sys.executable, str(launcher)],
            env=dict(os.environ),
            timeout_seconds=1,
            progress=stages.append,
        )
    elapsed = time.monotonic() - started
    child_pid = int(child_pid_file.read_text(encoding="utf-8").strip())
    try:
        assert stages == ["Installing LoopX Workbench dependencies"]
        assert elapsed < 3.0, (
            f"installer timeout waited on inherited stdout writer "
            f"(separate_session={separate_session}, elapsed={elapsed:.2f}s)"
        )
        if not separate_session:
            # Same-process-group child must be terminated when the installer times out.
            deadline = time.monotonic() + 2.0
            alive = True
            while time.monotonic() < deadline:
                try:
                    os.kill(child_pid, 0)
                except ProcessLookupError:
                    alive = False
                    break
                time.sleep(0.05)
            assert alive is False, f"same-group child pid {child_pid} still alive after timeout"
    finally:
        try:
            os.kill(child_pid, signal.SIGKILL)
        except OSError:
            pass


def test_desktop_upgrade_reports_sanitized_phase_transitions(tmp_path: Path, monkeypatch):
    from loopx.cli_commands import support_control_upgrade as upgrade_mod

    app = tmp_path / "LoopX.app"
    (app / "Contents/MacOS").mkdir(parents=True)
    receipt_dir = tmp_path / "receipts"
    receipt_dir.mkdir()
    monkeypatch.setattr(upgrade_mod, "_receipt_directory", lambda: receipt_dir)

    observed_req: dict[str, str] = {}

    def fake_restart(_app, request_id, channel, _timeout, *, target=None):
        observed_req["id"] = request_id
        observed_req["channel"] = channel

    receipt_sequence = [
        {"phase": "downloading", "update_checked": False, "pid": os.getpid()},
        {"phase": "installing", "update_checked": False, "pid": os.getpid()},
        {
            "phase": "ready",
            "app_version": "2.4.3",
            "bundled_source_revision": "b" * 40,
            "update_checked": True,
            "pid": os.getpid(),
            "runtime_identity": {"package_version": "2.4.3"},
        },
    ]

    def fake_sleep(_seconds):
        if receipt_sequence:
            entry = receipt_sequence.pop(0)
            (receipt_dir / f"{observed_req['id']}.json").write_text(
                json.dumps({**entry, "request_id": observed_req["id"], "channel": observed_req["channel"]}),
                encoding="utf-8",
            )

    monkeypatch.setattr(upgrade_mod, "_restart_app", fake_restart)
    monkeypatch.setattr(upgrade_mod.time, "sleep", fake_sleep)
    monkeypatch.setattr(
        upgrade_mod,
        "desktop_installation_status",
        lambda *_a, **_kw: {"apps": [{"app_version": "2.4.3", "bundled_source_revision": "b" * 40}]},
    )

    stages: list[str] = []
    result = upgrade_mod._upgrade_desktop(
        {
            "application": str(app),
            "channel": "main",
            "app_version": "2.2.0",
            "preparation_supported": False,
        },
        timeout_seconds=10,
        progress=stages.append,
    )
    assert result["ok"] is True and result["status"] == "ready"
    assert stages == [
        "Restarting LoopX Desktop App",
        "Verifying LoopX Desktop App services",
        "Downloading LoopX Desktop App update",
        "Installing LoopX Desktop App update",
    ]


def test_desktop_upgrade_keeps_receipt_supervision_and_prepared_dir_on_post_restart_progress_error(
    tmp_path: Path, monkeypatch
):
    import errno
    import plistlib
    import threading
    import time
    from loopx.cli_commands import support_control_upgrade as upgrade_mod
    from loopx.file_lock import exclusive_file_lock

    app = tmp_path / "LoopX.app"
    macos_dir = app / "Contents/MacOS"
    macos_dir.mkdir(parents=True)
    helper = macos_dir / "LoopX"
    receipt_dir = tmp_path / "receipts"
    receipt_dir.mkdir()
    helper.write_text(
        "\n".join([
            "#!/usr/bin/env python3",
            "import json, pathlib, sys",
            "req = next(a.split('=', 1)[1] for a in sys.argv[1:] if a.startswith('--loopx-upgrade-request='))",
            "channel = next(a.split('=', 1)[1] for a in sys.argv[1:] if a.startswith('--loopx-upgrade-channel='))",
            f"prepared = pathlib.Path({str(receipt_dir)!r}) / f'{{req}}.prepared'",
            "prepared.mkdir(parents=True, exist_ok=True)",
            "(prepared / 'candidate.tar.gz').write_text('signed-archive', encoding='utf-8')",
            "print(json.dumps({'ok': True, 'channel': channel, 'target': '2.4.4'}))",
        ]) + "\n",
        encoding="utf-8",
    )
    helper.chmod(0o755)
    (app / "Contents/Info.plist").write_bytes(
        plistlib.dumps({"CFBundleExecutable": "LoopX"})
    )

    monkeypatch.setattr(upgrade_mod, "_receipt_directory", lambda: receipt_dir)
    monkeypatch.setattr(
        upgrade_mod,
        "desktop_installation_status",
        lambda *_a, **_kw: {"apps": [{"app_version": "2.4.4", "bundled_source_revision": "c" * 40}]},
    )

    worker_lock = tmp_path / "install.worker"
    observed: dict[str, Any] = {}
    reader_threads: list[threading.Thread] = []

    def fake_restart(_app, request_id, channel, _timeout, *, target=None):
        observed["request_id"] = request_id
        observed["target"] = target

        def delayed_reader() -> None:
            time.sleep(0.35)
            prepared_file = receipt_dir / f"{request_id}.prepared" / "candidate.tar.gz"
            observed["prepared_exists_on_read"] = prepared_file.is_file()
            observed["prepared_content"] = (
                prepared_file.read_text(encoding="utf-8") if prepared_file.is_file() else None
            )
            try:
                with exclusive_file_lock(worker_lock, timeout_seconds=0, operation="probe"):
                    observed["lock_held_during_wait"] = False
            except TimeoutError:
                observed["lock_held_during_wait"] = True
            (receipt_dir / f"{request_id}.json").write_text(
                json.dumps({
                    "request_id": request_id,
                    "channel": channel,
                    "phase": "ready",
                    "app_version": "2.4.4",
                    "bundled_source_revision": "c" * 40,
                    "update_checked": True,
                    "pid": os.getpid(),
                    "runtime_identity": {"package_version": "2.4.4"},
                }),
                encoding="utf-8",
            )

        thread = threading.Thread(target=delayed_reader, daemon=True)
        reader_threads.append(thread)
        thread.start()

    monkeypatch.setattr(upgrade_mod, "_restart_app", fake_restart)

    def fail_on_verify(stage: str) -> None:
        if stage == "Verifying LoopX Desktop App services":
            raise OSError(errno.ENOSPC, "No space left on device")

    plan = {
        "application": str(app),
        "channel": "main",
        "app_version": "2.2.0",
        "preparation_supported": True,
    }
    with exclusive_file_lock(worker_lock, timeout_seconds=0, operation="worker"):
        result = upgrade_mod._upgrade_desktop(
            plan, timeout_seconds=5, progress=fail_on_verify
        )
    for thread in reader_threads:
        thread.join(timeout=2)

    assert observed["prepared_exists_on_read"] is True
    assert observed["prepared_content"] == "signed-archive"
    assert observed["lock_held_during_wait"] is True
    assert result["ok"] is True
    assert result["status"] == "ready"
    assert result["progress_error"] == "OSError"
    assert not (receipt_dir / f"{observed['request_id']}.prepared").exists()
    assert not (receipt_dir / f"{observed['request_id']}.json").exists()

    # True readback timeout after a post-restart progress failure must still clean up.
    timed_out_req: dict[str, str] = {}

    def noop_restart(_app, request_id, _channel, _timeout, *, target=None):
        timed_out_req["request_id"] = request_id

    monkeypatch.setattr(upgrade_mod, "_restart_app", noop_restart)
    timeout_result = upgrade_mod._upgrade_desktop(
        plan, timeout_seconds=1, progress=fail_on_verify
    )
    assert timeout_result["ok"] is False
    assert timeout_result["status"] == "readback_timeout"
    assert timeout_result["progress_error"] == "OSError"
    assert not (receipt_dir / f"{timed_out_req['request_id']}.prepared").exists()
    assert not (receipt_dir / f"{timed_out_req['request_id']}.json").exists()


def test_app_restart_strips_update_worker_env_vars(monkeypatch):
    monkeypatch.setenv("LOOPX_BIN", "/synthetic/pinned/loopx")
    monkeypatch.setenv("LOOPX_UPDATE_WORKER", "1")
    monkeypatch.setenv("LOOPX_UPDATE_OPERATION_ID", "op-12345")
    monkeypatch.setenv("LOOPX_UPDATE_STATUS_PATH", "/synthetic/status.json")
    monkeypatch.setenv("LOOPX_KEEP_ME", "preserved")
    with mock.patch("loopx.cli_commands.support_control_upgrade.subprocess.run") as run:
        _restart_app(Path("/synthetic/LoopX.app"), "a" * 32, "main", 60)
    launch_kwargs = run.call_args_list[1].kwargs
    child_env = launch_kwargs["env"]
    assert "LOOPX_UPDATE_WORKER" not in child_env
    assert "LOOPX_UPDATE_OPERATION_ID" not in child_env
    assert "LOOPX_UPDATE_STATUS_PATH" not in child_env
    assert child_env["LOOPX_BIN"] == "/synthetic/pinned/loopx"
    assert child_env["LOOPX_KEEP_ME"] == "preserved"


def _setup_release_wrapper(tmp_path: Path, release_id: str) -> tuple[Path, Path]:
    releases_dir = tmp_path / "releases"
    release_root = releases_dir / release_id
    wrapper = release_root / "scripts/loopx"
    wrapper.parent.mkdir(parents=True, exist_ok=True)
    wrapper.write_text("#!/usr/bin/env sh\nexit 0\n", encoding="utf-8")
    return releases_dir, release_root


def test_refresh_running_workbench_restarts_idle_rebuilt_daemon_and_redacts_access_url(
    tmp_path: Path, monkeypatch
):
    from loopx.cli_commands import support_control_upgrade as upgrade_mod

    releases_dir, new_release = _setup_release_wrapper(tmp_path, "20261214T042211Z")
    old_release = releases_dir / "20261213T171903Z"
    old_release.mkdir(parents=True, exist_ok=True)
    wb_dir = tmp_path / "wb-home/apps/workbench"
    _make_built_workbench(wb_dir)
    state_dir = tmp_path / "wb state"
    state_dir.mkdir()
    (state_dir / "launch.json").write_text(
        json.dumps({"appDir": str(wb_dir), "appDirPinned": False, "sourceRoot": str(old_release)}),
        encoding="utf-8",
    )
    monkeypatch.setenv("LOOPX_RELEASES_DIR", str(releases_dir))
    monkeypatch.setenv("LOOPX_UPDATE_WORKER", "1")
    monkeypatch.setenv("LOOPX_UPDATE_OPERATION_ID", "op-fixture-123")
    monkeypatch.setenv("LOOPX_UPDATE_STATUS_PATH", str(tmp_path / "status.json"))

    calls: list[tuple[list[str], dict[str, str]]] = []

    def fake_run(cmd, **kwargs):
        calls.append((cmd, kwargs.get("env", {})))
        sub = cmd[4]
        if sub == "status":
            return subprocess.CompletedProcess(
                cmd,
                0,
                json.dumps(
                    {
                        "ok": True,
                        "service": "loopx-workbench",
                        "instance_id": "inst-1",
                        "state": "running",
                        "app_dir": str(wb_dir),
                        "state_dir": str(state_dir),
                        "running_threads": 0,
                        "core": {"url": "http://127.0.0.1:8767", "reachable": True, "managed": False},
                    }
                ),
                "",
            )
        if sub == "stop":
            assert "--force" not in cmd
            return subprocess.CompletedProcess(cmd, 0, json.dumps({"ok": True, "state": "stopped"}), "")
        if sub == "start":
            (state_dir / "launch.json").write_text(
                json.dumps({"appDir": str(wb_dir), "appDirPinned": False, "sourceRoot": str(new_release)}),
                encoding="utf-8",
            )
            return subprocess.CompletedProcess(
                cmd,
                0,
                json.dumps(
                    {
                        "ok": True,
                        "state": "running",
                        "app_dir": str(wb_dir),
                        "state_dir": str(state_dir),
                        "access_url": "http://127.0.0.1:8796/#access=synthetic-do-not-leak",
                    }
                ),
                "",
            )
        raise AssertionError(f"unexpected subcommand: {cmd}")

    monkeypatch.setattr(upgrade_mod.subprocess, "run", fake_run)
    payload = {
        "ok": True,
        "execute_requested": True,
        "execution": {
            "installed_runtime_identity": {
                "package_version": "2.4.3",
                "release_id": "20261214T042211Z",
                "source_revision": "a" * 40,
            }
        },
        "desktop_upgrade": {"status": "planned"},
    }
    workbench = {
        "ok": True,
        "status": "updated",
        "revision": "a" * 40,
        "workbench_dir": str(wb_dir),
        "changes_applied": True,
    }
    refreshed = upgrade_mod._refresh_running_workbench(payload, workbench, timeout_seconds=30)
    assert refreshed["ok"] is True
    assert refreshed["daemon_restart"] == "restarted"
    assert "synthetic-do-not-leak" not in json.dumps(refreshed)
    assert [c[0][4] for c in calls] == ["status", "stop", "start"]
    assert calls[1][0] == [
        str(new_release / "scripts/loopx"),
        "--format",
        "json",
        "workbench",
        "stop",
        "--state-dir",
        str(state_dir),
        "--expected-instance-id",
        "inst-1",
    ]
    assert calls[2][0] == [str(new_release / "scripts/loopx"), "--format", "json", "workbench", "start", "--state-dir", str(state_dir)]
    for _, env in calls:
        assert "LOOPX_UPDATE_WORKER" not in env
        assert "LOOPX_UPDATE_OPERATION_ID" not in env
        assert "LOOPX_UPDATE_STATUS_PATH" not in env
    md = render_upgrade_markdown({**payload, "workbench_upgrade": refreshed, "desktop_upgrade": {"status": "ready", "readback": {"app_version": "2.0.0"}}})
    assert "- Workbench: updated (daemon restarted)" in md


def test_refresh_running_workbench_restarts_on_stale_source_root_and_preserves_managed_core(
    tmp_path: Path, monkeypatch
):
    from loopx.cli_commands import support_control_upgrade as upgrade_mod

    releases_dir, new_release = _setup_release_wrapper(tmp_path, "20261214T042211Z")
    old_release = releases_dir / "20261213T171903Z"
    old_release.mkdir(parents=True, exist_ok=True)
    wb_dir = tmp_path / "wb-home/apps/workbench"
    _make_built_workbench(wb_dir)
    state_dir = tmp_path / "state"
    state_dir.mkdir()
    (state_dir / "launch.json").write_text(
        json.dumps({"appDir": str(wb_dir), "appDirPinned": False, "sourceRoot": str(old_release)}),
        encoding="utf-8",
    )
    monkeypatch.setenv("LOOPX_RELEASES_DIR", str(releases_dir))
    seen: list[list[str]] = []

    def fake_run(cmd, **_kwargs):
        seen.append(cmd)
        sub = cmd[4]
        if sub == "status":
            return subprocess.CompletedProcess(
                cmd,
                0,
                json.dumps(
                    {
                        "ok": True,
                        "service": "loopx-workbench",
                        "instance_id": "inst-2",
                        "state": "running",
                        "app_dir": str(wb_dir),
                        "state_dir": str(state_dir),
                        "running_threads": 0,
                        "core": {"url": "http://127.0.0.1:8789", "reachable": True, "managed": True},
                    }
                ),
                "",
            )
        if sub == "stop":
            return subprocess.CompletedProcess(cmd, 0, json.dumps({"ok": True, "state": "stopped"}), "")
        (state_dir / "launch.json").write_text(
            json.dumps({"appDir": str(wb_dir), "appDirPinned": False, "sourceRoot": str(new_release)}),
            encoding="utf-8",
        )
        return subprocess.CompletedProcess(
            cmd,
            0,
            json.dumps({"ok": True, "state": "running", "app_dir": str(wb_dir), "state_dir": str(state_dir)}),
            "",
        )

    monkeypatch.setattr(upgrade_mod.subprocess, "run", fake_run)
    payload = {"execution": {"installed_runtime_identity": {"release_id": "20261214T042211Z"}}}
    workbench = {"ok": True, "status": "current", "workbench_dir": str(wb_dir), "changes_applied": False}
    result = upgrade_mod._refresh_running_workbench(payload, workbench, timeout_seconds=30)
    assert result["daemon_restart"] == "restarted"
    assert result["changes_applied"] is True
    assert seen[2] == [
        str(new_release / "scripts/loopx"),
        "--format",
        "json",
        "workbench",
        "start",
        "--state-dir",
        str(state_dir),
        "--with-core",
        "--core-port",
        "8789",
    ]


@pytest.mark.parametrize("race_busy", [False, True])
def test_refresh_running_workbench_defers_when_threads_are_active(
    tmp_path: Path, monkeypatch, race_busy: bool
):
    from loopx.cli_commands import support_control_upgrade as upgrade_mod

    releases_dir, _ = _setup_release_wrapper(tmp_path, "20261214T042211Z")
    wb_dir = tmp_path / "wb-home/apps/workbench"
    _make_built_workbench(wb_dir)
    state_dir = tmp_path / "state"
    state_dir.mkdir()
    monkeypatch.setenv("LOOPX_RELEASES_DIR", str(releases_dir))
    status_calls = 0
    seen_subs: list[str] = []

    def fake_run(cmd, **_kwargs):
        nonlocal status_calls
        sub = cmd[4]
        seen_subs.append(sub)
        if sub == "status":
            status_calls += 1
            threads = 0 if (race_busy and status_calls == 1) else 2
            return subprocess.CompletedProcess(
                cmd,
                0,
                json.dumps(
                    {
                        "ok": True,
                        "service": "loopx-workbench",
                        "instance_id": "inst-busy",
                        "state": "running",
                        "app_dir": str(wb_dir),
                        "state_dir": str(state_dir),
                        "running_threads": threads,
                    }
                ),
                "",
            )
        if sub == "stop":
            assert "--force" not in cmd
            return subprocess.CompletedProcess(cmd, 1, json.dumps({"ok": False, "error": "busy"}), "")
        raise AssertionError(f"must not call start when busy: {cmd}")

    monkeypatch.setattr(upgrade_mod.subprocess, "run", fake_run)
    payload = {"execution": {"installed_runtime_identity": {"release_id": "20261214T042211Z"}}}
    workbench = {"ok": True, "status": "updated", "workbench_dir": str(wb_dir), "changes_applied": True}
    result = upgrade_mod._refresh_running_workbench(payload, workbench, timeout_seconds=30)
    assert result["ok"] is True
    assert result["daemon_restart"] == "deferred_busy"
    assert result["restart_required"] is True
    assert "start" not in seen_subs
    if not race_busy:
        assert seen_subs == ["status"]
    else:
        assert seen_subs == ["status", "stop", "status"]
    md = render_upgrade_markdown(
        {
            "ok": True,
            "execute_requested": True,
            "execution": {"installed_runtime_identity": {"package_version": "2.4.3", "source_revision": "a" * 40}},
            "desktop_upgrade": {"status": "ready", "readback": {"app_version": "2.0.0"}},
            "workbench_upgrade": result,
        }
    )
    assert "daemon restart deferred" in md


@pytest.mark.parametrize("pinned", [False, True])
def test_refresh_running_workbench_respects_different_or_pinned_checkouts(
    tmp_path: Path, monkeypatch, pinned: bool
):
    from loopx.cli_commands import support_control_upgrade as upgrade_mod

    releases_dir, new_release = _setup_release_wrapper(tmp_path, "20261214T042211Z")
    old_bundled = releases_dir / "20261213T171903Z/apps/workbench"
    new_bundled = new_release / "apps/workbench"
    _make_built_workbench(old_bundled)
    _make_built_workbench(new_bundled)
    state_dir = tmp_path / "state"
    state_dir.mkdir()
    (state_dir / "launch.json").write_text(
        json.dumps({"appDir": str(old_bundled), "appDirPinned": pinned, "sourceRoot": str(releases_dir / "20261213T171903Z")}),
        encoding="utf-8",
    )
    monkeypatch.setenv("LOOPX_RELEASES_DIR", str(releases_dir))
    seen: list[str] = []

    def fake_run(cmd, **_kwargs):
        sub = cmd[4]
        seen.append(sub)
        if sub == "status":
            return subprocess.CompletedProcess(
                cmd,
                0,
                json.dumps(
                    {
                        "ok": True,
                        "service": "loopx-workbench",
                        "instance_id": "inst-pinned",
                        "state": "running",
                        "app_dir": str(old_bundled),
                        "state_dir": str(state_dir),
                        "running_threads": 0,
                    }
                ),
                "",
            )
        if sub == "stop":
            return subprocess.CompletedProcess(cmd, 0, json.dumps({"ok": True, "state": "stopped"}), "")
        (state_dir / "launch.json").write_text(
            json.dumps({"appDir": str(new_bundled), "appDirPinned": False, "sourceRoot": str(new_release)}),
            encoding="utf-8",
        )
        return subprocess.CompletedProcess(
            cmd,
            0,
            json.dumps({"ok": True, "state": "running", "app_dir": str(new_bundled), "state_dir": str(state_dir)}),
            "",
        )

    monkeypatch.setattr(upgrade_mod.subprocess, "run", fake_run)
    payload = {"execution": {"installed_runtime_identity": {"release_id": "20261214T042211Z"}}}
    workbench = {"ok": True, "status": "bundled", "workbench_dir": str(new_bundled), "changes_applied": False}
    result = upgrade_mod._refresh_running_workbench(payload, workbench, timeout_seconds=30)
    if pinned:
        assert result["daemon_restart"] == "skipped_different_app_dir"
        assert seen == ["status"]
    else:
        assert result["daemon_restart"] == "restarted"
        assert seen == ["status", "stop", "start"]


def test_finish_upgrade_fails_loudly_if_stopped_workbench_cannot_restart(tmp_path: Path, monkeypatch):
    from loopx.cli_commands import support_control_upgrade as upgrade_mod

    releases_dir, _ = _setup_release_wrapper(tmp_path, "20261214T042211Z")
    wb_dir = tmp_path / "wb-home/apps/workbench"
    _make_built_workbench(wb_dir)
    monkeypatch.setenv("LOOPX_RELEASES_DIR", str(releases_dir))
    order: list[str] = []

    def fake_run(cmd, **_kwargs):
        sub = cmd[4]
        order.append(f"wb:{sub}")
        if sub == "status":
            return subprocess.CompletedProcess(
                cmd,
                0,
                json.dumps({"ok": True, "service": "loopx-workbench", "instance_id": "inst-fail", "state": "running", "app_dir": str(wb_dir), "running_threads": 0}),
                "",
            )
        if sub == "stop":
            return subprocess.CompletedProcess(cmd, 0, json.dumps({"ok": True, "state": "stopped"}), "")
        return subprocess.CompletedProcess(cmd, 1, json.dumps({"ok": False, "error": "port in use"}), "")

    def fake_desktop(*_args, **_kwargs):
        order.append("desktop")
        return {"ok": True, "status": "ready", "readback": {"app_version": "2.0.0"}}

    monkeypatch.setattr(upgrade_mod.subprocess, "run", fake_run)
    monkeypatch.setattr(
        upgrade_mod,
        "_sync_workbench_for_upgrade",
        lambda *_args, **_kwargs: {
            "ok": True,
            "status": "updated",
            "revision": "a" * 40,
            "workbench_dir": str(wb_dir),
            "changes_applied": True,
        },
    )
    monkeypatch.setattr(upgrade_mod, "_upgrade_desktop", fake_desktop)

    result = finish_upgrade(
        {
            "ok": True,
            "execute_requested": True,
            "execution": {"installed_runtime_identity": {"package_version": "2.4.3", "release_id": "20261214T042211Z"}},
            "desktop_upgrade": {"status": "planned"},
        },
        timeout_seconds=10,
    )
    assert order == ["wb:status", "wb:stop", "wb:start", "desktop"]
    assert result["ok"] is False
    assert result["upgrade_complete"] is False
    assert result["workbench_upgrade"]["status"] == "restart_failed"
    assert result["workbench_upgrade"]["daemon_restart"] == "restart_failed"
    assert "loopx workbench start" in result["recommended_action"]


@pytest.mark.parametrize("daemon_state,expected", [("stopped", "not_running"), ("running", "not_needed")])
def test_refresh_running_workbench_skips_when_stopped_or_already_current(
    tmp_path: Path, monkeypatch, daemon_state: str, expected: str
):
    from loopx.cli_commands import support_control_upgrade as upgrade_mod

    releases_dir, new_release = _setup_release_wrapper(tmp_path, "20261214T042211Z")
    wb_dir = tmp_path / "wb-home/apps/workbench"
    _make_built_workbench(wb_dir)
    state_dir = tmp_path / "state"
    state_dir.mkdir()
    (state_dir / "launch.json").write_text(
        json.dumps({"appDir": str(wb_dir), "appDirPinned": False, "sourceRoot": str(new_release)}),
        encoding="utf-8",
    )
    monkeypatch.setenv("LOOPX_RELEASES_DIR", str(releases_dir))
    seen: list[str] = []

    def fake_run(cmd, **_kwargs):
        seen.append(cmd[4])
        body = (
            {"ok": True, "state": "stopped"}
            if daemon_state == "stopped"
            else {
                "ok": True,
                "service": "loopx-workbench",
                "instance_id": "inst-cur",
                "state": "running",
                "app_dir": str(wb_dir),
                "state_dir": str(state_dir),
                "running_threads": 0,
            }
        )
        return subprocess.CompletedProcess(cmd, 0, json.dumps(body), "")

    monkeypatch.setattr(upgrade_mod.subprocess, "run", fake_run)
    payload = {"execution": {"installed_runtime_identity": {"release_id": "20261214T042211Z"}}}
    workbench = {"ok": True, "status": "current", "workbench_dir": str(wb_dir), "changes_applied": False}
    result = upgrade_mod._refresh_running_workbench(payload, workbench, timeout_seconds=30)
    assert result["ok"] is True
    assert result["daemon_restart"] == expected
    assert seen == ["status"]


def _start_unix_workbench_listener(
    socket_path: Path,
    status_payload: dict,
    *,
    shutdown_delay_seconds: float | None = None,
):
    import socket as sock_mod
    import threading

    live_status = dict(status_payload)
    stop_requests: list[dict] = []
    closed = threading.Event()
    timers: list[threading.Timer] = []
    srv = sock_mod.socket(sock_mod.AF_UNIX, sock_mod.SOCK_STREAM)
    if socket_path.exists():
        socket_path.unlink()
    srv.bind(str(socket_path))
    srv.listen(8)
    srv.settimeout(0.1)

    def close_listener() -> None:
        closed.set()
        try:
            srv.close()
        except OSError:
            pass
        if socket_path.exists():
            try:
                socket_path.unlink()
            except OSError:
                pass

    def serve() -> None:
        while not closed.is_set():
            try:
                conn, _ = srv.accept()
            except sock_mod.timeout:
                continue
            except OSError:
                break
            with conn:
                try:
                    raw = conn.recv(8192).decode("utf-8", "replace")
                except OSError:
                    continue
                if not raw:
                    continue
                head_lines = raw.split("\r\n")
                req_line = head_lines[0] if head_lines else ""
                parts = req_line.split(" ")
                method = parts[0] if len(parts) > 0 else ""
                path = parts[1] if len(parts) > 1 else ""
                headers = {}
                for line in head_lines[1:]:
                    if ":" in line:
                        k, v = line.split(":", 1)
                        headers[k.strip().lower()] = v.strip()
                if method == "GET" and path == "/status":
                    code, body = 200, dict(live_status)
                elif method == "POST" and path == "/access":
                    if headers.get("x-loopx-instance") != live_status.get("instance_id"):
                        code, body = 409, {"ok": False, "error": "Workbench instance changed; retry status."}
                    else:
                        code, body = 200, {
                            "ok": True,
                            "access_url": "http://127.0.0.1:8796/#access=synthetic-do-not-leak",
                        }
                elif method == "POST" and path.startswith("/stop"):
                    stop_requests.append({"path": path, "instance": headers.get("x-loopx-instance")})
                    if headers.get("x-loopx-instance") != live_status.get("instance_id"):
                        code, body = 409, {"ok": False, "error": "Workbench instance changed; retry status."}
                    else:
                        live_status["state"] = "stopping"
                        code, body = 200, {"ok": True, "state": "stopping", "instance_id": live_status.get("instance_id")}
                        if shutdown_delay_seconds is not None:
                            timer = threading.Timer(shutdown_delay_seconds, close_listener)
                            timer.daemon = True
                            timers.append(timer)
                            timer.start()
                else:
                    code, body = 404, {"ok": False, "error": "not found"}
                encoded = json.dumps(body).encode("utf-8")
                resp = (
                    f"HTTP/1.1 {code} OK\r\n"
                    "Content-Type: application/json\r\n"
                    f"Content-Length: {len(encoded)}\r\n"
                    "Connection: close\r\n\r\n"
                ).encode("utf-8") + encoded
                try:
                    conn.sendall(resp)
                except OSError:
                    continue

    thread = threading.Thread(target=serve, daemon=True)
    thread.start()

    def stop_server() -> None:
        for timer in timers:
            timer.cancel()
        close_listener()
        thread.join(timeout=2)

    return stop_server, stop_requests


@pytest.mark.skipif(sys.platform == "win32", reason="Unix domain sockets test")
@pytest.mark.parametrize(
    "scenario,expected_ok,expected_restart,expected_status",
    [
        ("pinned_independent", True, "skipped_different_app_dir", "updated"),
        ("current_upgraded_release", True, "not_needed", "bundled"),
        ("unpinned_old_bundled_release", False, "instance_changed", "refresh_required"),
    ],
)
def test_finish_upgrade_does_not_stop_replacement_pinned_instance_on_rebind(
    tmp_path: Path,
    monkeypatch,
    scenario: str,
    expected_ok: bool,
    expected_restart: str,
    expected_status: str,
):
    import tempfile
    from loopx.cli_commands import support_control_upgrade as upgrade_mod
    from loopx.cli_commands.support_control_upgrade import render_upgrade_markdown

    repo_root = Path(__file__).resolve().parents[1]
    releases_dir = tmp_path / "releases"
    old_release_a = releases_dir / "20261213T171903Z"
    old_release_b = releases_dir / "20261213T180000Z"
    new_release = releases_dir / "20261214T042211Z"
    (new_release / "scripts").mkdir(parents=True)
    wrapper = new_release / "scripts/loopx"
    wrapper.write_text(
        f"#!/bin/sh\nPYTHONPATH={repo_root} exec {sys.executable} -m loopx.cli \"$@\"\n",
        encoding="utf-8",
    )
    wrapper.chmod(0o755)
    bundled_scenario = scenario in {"current_upgraded_release", "unpinned_old_bundled_release"}
    if bundled_scenario:
        initial_dir = old_release_a / "apps/workbench"
        upgraded_dir = new_release / "apps/workbench"
        replacement_dir = (
            upgraded_dir if scenario == "current_upgraded_release" else old_release_b / "apps/workbench"
        )
        replacement_source_root = new_release if scenario == "current_upgraded_release" else old_release_b
        replacement_pinned = False
        sync_result = {
            "ok": True,
            "status": "bundled",
            "revision": "a" * 40,
            "workbench_dir": str(upgraded_dir),
            "changes_applied": False,
        }
    else:
        initial_dir = tmp_path / "wb-home/apps/workbench"
        upgraded_dir = initial_dir
        replacement_dir = tmp_path / "dev-b/apps/workbench"
        replacement_source_root = replacement_dir
        replacement_pinned = True
        sync_result = {
            "ok": True,
            "status": "updated",
            "revision": "a" * 40,
            "workbench_dir": str(upgraded_dir),
            "changes_applied": True,
        }
    for wb in (initial_dir, upgraded_dir, replacement_dir):
        _make_built_workbench(wb)

    with tempfile.TemporaryDirectory(prefix="wb-rebind-", dir="/tmp") as raw_state:
        state_dir = Path(raw_state)
        socket_path = state_dir / "lifecycle.sock"
        (state_dir / "launch.json").write_text(
            json.dumps({"appDir": str(initial_dir), "appDirPinned": False, "sourceRoot": str(old_release_a)}),
            encoding="utf-8",
        )
        stop_a, stops_a = _start_unix_workbench_listener(
            socket_path,
            {
                "ok": True,
                "service": "loopx-workbench",
                "instance_id": "inst-a",
                "state": "running",
                "pid": os.getpid(),
                "parent_pid": 0,
                "url": "http://127.0.0.1:8796",
                "app_dir": str(initial_dir),
                "state_dir": str(state_dir),
                "running_threads": 0,
            },
        )
        stop_b_holder: list = []

        def on_progress(stage: str) -> None:
            if "Restarting idle LoopX Workbench daemon" in stage:
                stop_a()
                (state_dir / "launch.json").write_text(
                    json.dumps({
                        "appDir": str(replacement_dir),
                        "appDirPinned": replacement_pinned,
                        "sourceRoot": str(replacement_source_root),
                    }),
                    encoding="utf-8",
                )
                stop_b, b_reqs = _start_unix_workbench_listener(
                    socket_path,
                    {
                        "ok": True,
                        "service": "loopx-workbench",
                        "instance_id": "inst-b",
                        "state": "running",
                        "pid": os.getpid(),
                        "parent_pid": 0,
                        "url": "http://127.0.0.1:8796",
                        "app_dir": str(replacement_dir),
                        "state_dir": str(state_dir),
                        "running_threads": 0,
                    },
                )
                stop_b_holder.append(stop_b)
                stop_b_holder.append(b_reqs)

        monkeypatch.setenv("LOOPX_RELEASES_DIR", str(releases_dir))
        monkeypatch.setenv("WORKBENCH_STATE_DIR", str(state_dir))
        monkeypatch.setattr(
            upgrade_mod,
            "_sync_workbench_for_upgrade",
            lambda *_args, **_kwargs: dict(sync_result),
        )
        monkeypatch.setattr(
            upgrade_mod,
            "_upgrade_desktop",
            lambda *_args, **_kwargs: {"ok": True, "status": "ready", "readback": {"app_version": "2.0.0"}},
        )
        try:
            result = finish_upgrade(
                {
                    "ok": True,
                    "execute_requested": True,
                    "execution": {
                        "installed_runtime_identity": {
                            "package_version": "2.4.3",
                            "release_id": "20261214T042211Z",
                        }
                    },
                    "desktop_upgrade": {"status": "planned"},
                },
                timeout_seconds=15,
                progress=on_progress,
            )
            assert stops_a == []
            assert stop_b_holder, "progress hook did not swap to instance B"
            assert stop_b_holder[1] == [], f"instance B must never receive /stop: {stop_b_holder[1]}"
            assert result["ok"] is expected_ok
            assert result["upgrade_complete"] is expected_ok
            assert result["workbench_upgrade"]["ok"] is expected_ok
            assert result["workbench_upgrade"]["status"] == expected_status
            assert result["workbench_upgrade"]["daemon_restart"] == expected_restart
            rendered = render_upgrade_markdown(result)
            if expected_ok:
                assert rendered.startswith("LoopX upgrade completed.")
            else:
                assert result["workbench_upgrade"]["restart_required"] is True
                assert "loopx workbench stop && loopx workbench start" in result["recommended_action"]
                assert rendered.startswith("LoopX upgrade incomplete.")
                assert "refresh_required" in rendered
                assert "loopx workbench stop && loopx workbench start" in rendered
        finally:
            stop_a()
            if stop_b_holder:
                stop_b_holder[0]()


@pytest.mark.parametrize("recheck_state,expected_ok,expected_restart", [
    ("stopping", False, "stop_timed_out"),
    ("stopped", True, "restarted"),
])
def test_finish_upgrade_distinguishes_stop_draining_timeout_from_deferred_busy(
    tmp_path: Path, monkeypatch, recheck_state: str, expected_ok: bool, expected_restart: str
):
    from loopx.cli_commands import support_control_upgrade as upgrade_mod

    releases_dir, new_release = _setup_release_wrapper(tmp_path, "20261214T042211Z")
    wb_dir = tmp_path / "wb-home/apps/workbench"
    _make_built_workbench(wb_dir)
    state_dir = tmp_path / "state"
    state_dir.mkdir()
    monkeypatch.setenv("LOOPX_RELEASES_DIR", str(releases_dir))
    status_calls = 0

    def fake_run(cmd, **_kwargs):
        nonlocal status_calls
        sub = cmd[4]
        if sub == "status":
            status_calls += 1
            if status_calls == 1:
                return subprocess.CompletedProcess(
                    cmd,
                    0,
                    json.dumps({
                        "ok": True,
                        "service": "loopx-workbench",
                        "instance_id": "inst-drain",
                        "state": "running",
                        "app_dir": str(wb_dir),
                        "state_dir": str(state_dir),
                        "running_threads": 0,
                    }),
                    "",
                )
            return subprocess.CompletedProcess(
                cmd,
                0,
                json.dumps({
                    "ok": True,
                    "service": "loopx-workbench",
                    "instance_id": "inst-drain",
                    "state": recheck_state,
                    "state_dir": str(state_dir),
                    "core": {"url": "http://127.0.0.1:8767", "reachable": False, "managed": False},
                }),
                "",
            )
        if sub == "stop":
            assert "--expected-instance-id" in cmd
            return subprocess.CompletedProcess(
                cmd,
                1,
                json.dumps({"ok": False, "state": "stopping", "error": "Shutdown has not finished; retry status."}),
                "",
            )
        (state_dir / "launch.json").write_text(
            json.dumps({"appDir": str(wb_dir), "appDirPinned": False, "sourceRoot": str(new_release)}),
            encoding="utf-8",
        )
        return subprocess.CompletedProcess(
            cmd,
            0,
            json.dumps({"ok": True, "state": "running", "app_dir": str(wb_dir), "state_dir": str(state_dir)}),
            "",
        )

    monkeypatch.setattr(upgrade_mod.subprocess, "run", fake_run)
    monkeypatch.setattr(
        upgrade_mod,
        "_sync_workbench_for_upgrade",
        lambda *_args, **_kwargs: {
            "ok": True,
            "status": "updated",
            "revision": "a" * 40,
            "workbench_dir": str(wb_dir),
            "changes_applied": True,
        },
    )
    monkeypatch.setattr(
        upgrade_mod,
        "_upgrade_desktop",
        lambda *_args, **_kwargs: {"ok": True, "status": "ready", "readback": {"app_version": "2.0.0"}},
    )
    result = finish_upgrade(
        {
            "ok": True,
            "execute_requested": True,
            "execution": {"installed_runtime_identity": {"package_version": "2.4.3", "release_id": "20261214T042211Z"}},
            "desktop_upgrade": {"status": "planned"},
        },
        timeout_seconds=10,
    )
    assert result["ok"] is expected_ok
    assert result["upgrade_complete"] is expected_ok
    assert result["workbench_upgrade"]["daemon_restart"] == expected_restart
    if not expected_ok:
        assert result["workbench_upgrade"]["status"] == "stop_timed_out"
        assert "still shutting down" in result["recommended_action"]


def test_refresh_running_workbench_refuses_stop_when_instance_id_is_missing(tmp_path: Path, monkeypatch):
    from loopx.cli_commands import support_control_upgrade as upgrade_mod

    releases_dir, _ = _setup_release_wrapper(tmp_path, "20261214T042211Z")
    wb_dir = tmp_path / "wb-home/apps/workbench"
    _make_built_workbench(wb_dir)
    monkeypatch.setenv("LOOPX_RELEASES_DIR", str(releases_dir))
    seen: list[str] = []

    def fake_run(cmd, **_kwargs):
        seen.append(cmd[4])
        return subprocess.CompletedProcess(
            cmd,
            0,
            json.dumps({
                "ok": True,
                "service": "loopx-workbench",
                "state": "running",
                "app_dir": str(wb_dir),
                "running_threads": 0,
            }),
            "",
        )

    monkeypatch.setattr(upgrade_mod.subprocess, "run", fake_run)
    payload = {"execution": {"installed_runtime_identity": {"release_id": "20261214T042211Z"}}}
    workbench = {"ok": True, "status": "updated", "workbench_dir": str(wb_dir), "changes_applied": True}
    result = upgrade_mod._refresh_running_workbench(payload, workbench, timeout_seconds=30)
    assert result["daemon_restart"] == "status_unavailable"
    assert seen == ["status"]


@pytest.mark.parametrize(
    "recheck_payload,expected_ok,expected_restart,expected_starts",
    [
        (
            {
                "ok": True,
                "service": "loopx-workbench",
                "instance_id": "inst-timeout",
                "state": "stopping",
                "core": {"url": "http://127.0.0.1:8767", "reachable": False, "managed": True},
            },
            False,
            "stop_timed_out",
            0,
        ),
        (
            {
                "ok": True,
                "service": "loopx-workbench",
                "instance_id": "inst-timeout",
                "state": "running",
                "running_threads": 0,
                "core": {"url": "http://127.0.0.1:8767", "reachable": True, "managed": True},
            },
            False,
            "stop_timed_out",
            0,
        ),
        (
            None,
            False,
            "stop_timed_out",
            0,
        ),
        (
            {
                "ok": True,
                "service": "loopx-workbench",
                "state": "stopped",
                "core": {"url": "http://127.0.0.1:8767", "reachable": True, "managed": True},
            },
            False,
            "stop_timed_out",
            0,
        ),
        (
            {
                "ok": True,
                "service": "loopx-workbench",
                "state": "stopped",
                "core": {"url": "http://127.0.0.1:8767", "reachable": False, "managed": True},
            },
            False,
            "stop_timed_out",
            0,
        ),
        (
            {
                "ok": True,
                "service": "loopx-workbench",
                "state": "stopped",
                "core": {"url": "http://127.0.0.1:8767", "reachable": False, "managed": False},
            },
            True,
            "restarted",
            1,
        ),
    ],
)
def test_finish_upgrade_reconciles_stop_subprocess_timeout(
    tmp_path: Path,
    monkeypatch,
    recheck_payload: dict | None,
    expected_ok: bool,
    expected_restart: str,
    expected_starts: int,
):
    from loopx.cli_commands import support_control_upgrade as upgrade_mod

    releases_dir, new_release = _setup_release_wrapper(tmp_path, "20261214T042211Z")
    wb_dir = tmp_path / "wb-home/apps/workbench"
    _make_built_workbench(wb_dir)
    state_dir = tmp_path / "state"
    state_dir.mkdir()
    monkeypatch.setenv("LOOPX_RELEASES_DIR", str(releases_dir))
    calls: list[list[str]] = []
    status_calls = 0

    def fake_run(cmd, **_kwargs):
        nonlocal status_calls
        calls.append(list(cmd))
        sub = cmd[4]
        if sub == "status":
            status_calls += 1
            if status_calls == 1:
                return subprocess.CompletedProcess(
                    cmd,
                    0,
                    json.dumps({
                        "ok": True,
                        "service": "loopx-workbench",
                        "instance_id": "inst-timeout",
                        "state": "running",
                        "app_dir": str(wb_dir),
                        "state_dir": str(state_dir),
                        "running_threads": 0,
                        "core": {"url": "http://127.0.0.1:8767", "reachable": True, "managed": True},
                    }),
                    "",
                )
            if recheck_payload is None:
                raise subprocess.TimeoutExpired(cmd=cmd, timeout=3)
            return subprocess.CompletedProcess(
                cmd,
                0,
                json.dumps({**recheck_payload, "state_dir": str(state_dir)}),
                "",
            )
        if sub == "stop":
            raise subprocess.TimeoutExpired(cmd=cmd, timeout=3)
        (state_dir / "launch.json").write_text(
            json.dumps({"appDir": str(wb_dir), "appDirPinned": False, "sourceRoot": str(new_release)}),
            encoding="utf-8",
        )
        return subprocess.CompletedProcess(
            cmd,
            0,
            json.dumps({"ok": True, "state": "running", "app_dir": str(wb_dir), "state_dir": str(state_dir)}),
            "",
        )

    monkeypatch.setattr(upgrade_mod.subprocess, "run", fake_run)
    monkeypatch.setattr(
        upgrade_mod,
        "_sync_workbench_for_upgrade",
        lambda *_args, **_kwargs: {
            "ok": True,
            "status": "updated",
            "revision": "a" * 40,
            "workbench_dir": str(wb_dir),
            "changes_applied": True,
        },
    )
    monkeypatch.setattr(
        upgrade_mod,
        "_upgrade_desktop",
        lambda *_args, **_kwargs: {"ok": True, "status": "ready", "readback": {"app_version": "2.0.0"}},
    )
    result = finish_upgrade(
        {
            "ok": True,
            "execute_requested": True,
            "execution": {"installed_runtime_identity": {"package_version": "2.4.3", "release_id": "20261214T042211Z"}},
            "desktop_upgrade": {"status": "planned"},
        },
        timeout_seconds=3,
    )
    stop_calls = [cmd for cmd in calls if cmd[4] == "stop"]
    start_calls = [cmd for cmd in calls if cmd[4] == "start"]
    assert len(stop_calls) == 1
    assert len(start_calls) == expected_starts
    assert result["ok"] is expected_ok
    assert result["upgrade_complete"] is expected_ok
    assert result["workbench_upgrade"]["daemon_restart"] == expected_restart
    if expected_ok:
        assert "--with-core" in start_calls[0]
    else:
        assert result["workbench_upgrade"]["status"] == "stop_timed_out"
        assert result["workbench_upgrade"]["restart_error"] == "TimeoutExpired"
        assert "still shutting down" in result["recommended_action"]


@pytest.mark.parametrize(
    "use_different_dir,expected_ok,expected_restart",
    [
        (True, True, "skipped_different_app_dir"),
        (False, False, "instance_changed"),
    ],
)
def test_finish_upgrade_stop_timeout_with_replacement_instance_never_restops(
    tmp_path: Path,
    monkeypatch,
    use_different_dir: bool,
    expected_ok: bool,
    expected_restart: str,
):
    from loopx.cli_commands import support_control_upgrade as upgrade_mod

    releases_dir, _ = _setup_release_wrapper(tmp_path, "20261214T042211Z")
    wb_dir = tmp_path / "wb-home/apps/workbench"
    dev_dir = tmp_path / "dev-b/apps/workbench"
    _make_built_workbench(wb_dir)
    _make_built_workbench(dev_dir)
    state_dir = tmp_path / "state"
    state_dir.mkdir()
    monkeypatch.setenv("LOOPX_RELEASES_DIR", str(releases_dir))
    calls: list[list[str]] = []
    status_calls = 0

    def fake_run(cmd, **_kwargs):
        nonlocal status_calls
        calls.append(list(cmd))
        sub = cmd[4]
        if sub == "status":
            status_calls += 1
            if status_calls == 1:
                return subprocess.CompletedProcess(
                    cmd,
                    0,
                    json.dumps({
                        "ok": True,
                        "service": "loopx-workbench",
                        "instance_id": "inst-a",
                        "state": "running",
                        "app_dir": str(wb_dir),
                        "state_dir": str(state_dir),
                        "running_threads": 0,
                    }),
                    "",
                )
            return subprocess.CompletedProcess(
                cmd,
                0,
                json.dumps({
                    "ok": True,
                    "service": "loopx-workbench",
                    "instance_id": "inst-b",
                    "state": "running",
                    "app_dir": str(dev_dir if use_different_dir else wb_dir),
                    "state_dir": str(state_dir),
                    "running_threads": 0,
                    "core": {"url": "http://127.0.0.1:8767", "reachable": False, "managed": False},
                }),
                "",
            )
        if sub == "stop":
            raise subprocess.TimeoutExpired(cmd=cmd, timeout=3)
        raise AssertionError(f"unexpected workbench command: {cmd}")

    monkeypatch.setattr(upgrade_mod.subprocess, "run", fake_run)
    monkeypatch.setattr(
        upgrade_mod,
        "_sync_workbench_for_upgrade",
        lambda *_args, **_kwargs: {
            "ok": True,
            "status": "updated",
            "revision": "a" * 40,
            "workbench_dir": str(wb_dir),
            "changes_applied": True,
        },
    )
    monkeypatch.setattr(
        upgrade_mod,
        "_upgrade_desktop",
        lambda *_args, **_kwargs: {"ok": True, "status": "ready", "readback": {"app_version": "2.0.0"}},
    )
    result = finish_upgrade(
        {
            "ok": True,
            "execute_requested": True,
            "execution": {"installed_runtime_identity": {"package_version": "2.4.3", "release_id": "20261214T042211Z"}},
            "desktop_upgrade": {"status": "planned"},
        },
        timeout_seconds=3,
    )
    stop_calls = [cmd for cmd in calls if cmd[4] == "stop"]
    assert len(stop_calls) == 1
    assert stop_calls[0][-2:] == ["--expected-instance-id", "inst-a"]
    assert [cmd for cmd in calls if cmd[4] == "start"] == []
    assert result["ok"] is expected_ok
    assert result["upgrade_complete"] is expected_ok
    assert result["workbench_upgrade"]["daemon_restart"] == expected_restart


@pytest.mark.skipif(sys.platform == "win32", reason="Unix domain sockets test")
def test_finish_upgrade_real_unix_socket_outer_stop_timeout_does_not_report_complete(
    tmp_path: Path, monkeypatch
):
    import tempfile
    import time
    from loopx.cli_commands import support_control_upgrade as upgrade_mod

    repo_root = Path(__file__).resolve().parents[1]
    releases_dir = tmp_path / "releases"
    new_release = releases_dir / "20261214T042211Z"
    (new_release / "scripts").mkdir(parents=True)
    wrapper = new_release / "scripts/loopx"
    start_log = tmp_path / "start-calls.log"
    wrapper.write_text(
        "#!/bin/sh\n"
        f"for arg in \"$@\"; do if [ \"$arg\" = \"start\" ]; then echo \"$*\" >> \"{start_log}\"; fi; done\n"
        f"PYTHONPATH={repo_root} exec {sys.executable} -m loopx.cli \"$@\"\n",
        encoding="utf-8",
    )
    wrapper.chmod(0o755)
    wb_dir = tmp_path / "wb-home/apps/workbench"
    _make_built_workbench(wb_dir)

    with tempfile.TemporaryDirectory(prefix="wb-timeout-", dir="/tmp") as raw_state:
        state_dir = Path(raw_state)
        socket_path = state_dir / "lifecycle.sock"
        (state_dir / "launch.json").write_text(
            json.dumps({
                "appDir": str(wb_dir),
                "appDirPinned": False,
                "sourceRoot": str(releases_dir / "20261213T171903Z"),
            }),
            encoding="utf-8",
        )
        stop_srv, stop_requests = _start_unix_workbench_listener(
            socket_path,
            {
                "ok": True,
                "service": "loopx-workbench",
                "instance_id": "inst-slow",
                "state": "running",
                "pid": os.getpid(),
                "parent_pid": 0,
                "url": "http://127.0.0.1:8796",
                "app_dir": str(wb_dir),
                "state_dir": str(state_dir),
                "running_threads": 0,
            },
            shutdown_delay_seconds=5.0,
        )
        monkeypatch.setenv("LOOPX_RELEASES_DIR", str(releases_dir))
        monkeypatch.setenv("WORKBENCH_STATE_DIR", str(state_dir))
        monkeypatch.setattr(
            upgrade_mod,
            "_sync_workbench_for_upgrade",
            lambda *_args, **_kwargs: {
                "ok": True,
                "status": "updated",
                "revision": "a" * 40,
                "workbench_dir": str(wb_dir),
                "changes_applied": True,
            },
        )
        monkeypatch.setattr(
            upgrade_mod,
            "_upgrade_desktop",
            lambda *_args, **_kwargs: {"ok": True, "status": "ready", "readback": {"app_version": "2.0.0"}},
        )
        try:
            result = finish_upgrade(
                {
                    "ok": True,
                    "execute_requested": True,
                    "execution": {
                        "installed_runtime_identity": {
                            "package_version": "2.4.3",
                            "release_id": "20261214T042211Z",
                        }
                    },
                    "desktop_upgrade": {"status": "planned"},
                },
                timeout_seconds=3,
            )
            assert result["ok"] is False
            assert result["upgrade_complete"] is False
            assert result["workbench_upgrade"]["ok"] is False
            assert result["workbench_upgrade"]["status"] == "stop_timed_out"
            assert result["workbench_upgrade"]["daemon_restart"] == "stop_timed_out"
            assert result["workbench_upgrade"]["restart_error"] == "TimeoutExpired"
            assert "still shutting down" in result["recommended_action"]
            assert stop_requests == [{"path": "/stop", "instance": "inst-slow"}]
            assert not start_log.exists()
            deadline = time.monotonic() + 5.0
            while socket_path.exists() and time.monotonic() < deadline:
                time.sleep(0.05)
            assert not socket_path.exists()
        finally:
            stop_srv()


@pytest.mark.skipif(sys.platform == "win32", reason="Unix domain sockets test")
@pytest.mark.parametrize(
    "scenario,expected_ok,expected_restart,expected_status",
    [
        ("stale_source_root", False, "stale_runtime_reused", "refresh_required"),
        ("unpinned_old_bundled_release", False, "stale_runtime_reused", "refresh_required"),
        ("pinned_old_bundled_release", True, "skipped_different_app_dir", "bundled"),
        ("independent_pinned_dir", True, "skipped_different_app_dir", "updated"),
        ("upgraded_new_release", True, "restarted", "updated"),
    ],
)
def test_finish_upgrade_stop_to_start_concurrent_launch_verifies_adoption(
    tmp_path: Path,
    monkeypatch,
    scenario: str,
    expected_ok: bool,
    expected_restart: str,
    expected_status: str,
):
    import tempfile
    from loopx.cli_commands import support_control_upgrade as upgrade_mod

    repo_root = Path(__file__).resolve().parents[1]
    releases_dir = tmp_path / "releases"
    old_release = releases_dir / "20261213T171903Z"
    new_release = releases_dir / "20261214T042211Z"
    old_release.mkdir(parents=True)
    (new_release / "scripts").mkdir(parents=True)
    wrapper = new_release / "scripts/loopx"
    wrapper.write_text(
        f"#!/bin/sh\nPYTHONPATH={repo_root} exec {sys.executable} -m loopx.cli \"$@\"\n",
        encoding="utf-8",
    )
    wrapper.chmod(0o755)
    wb_dir = tmp_path / "wb-home/apps/workbench"
    dev_b_dir = tmp_path / "dev-b/apps/workbench"
    old_bundled_dir = old_release / "apps/workbench"
    new_bundled_dir = new_release / "apps/workbench"
    _make_built_workbench(wb_dir)
    _make_built_workbench(dev_b_dir)
    _make_built_workbench(old_bundled_dir)
    _make_built_workbench(new_bundled_dir)

    bundled_scenario = scenario in {"unpinned_old_bundled_release", "pinned_old_bundled_release"}
    initial_app_dir = old_bundled_dir if bundled_scenario else wb_dir

    with tempfile.TemporaryDirectory(prefix="wb-race-", dir="/tmp") as raw_state:
        state_dir = Path(raw_state)
        socket_path = state_dir / "lifecycle.sock"
        (state_dir / "launch.json").write_text(
            json.dumps({"appDir": str(initial_app_dir), "appDirPinned": False, "sourceRoot": str(old_release)}),
            encoding="utf-8",
        )
        stop_a, stops_a = _start_unix_workbench_listener(
            socket_path,
            {
                "ok": True,
                "service": "loopx-workbench",
                "instance_id": "inst-a",
                "state": "running",
                "pid": os.getpid(),
                "parent_pid": 0,
                "url": "http://127.0.0.1:8796",
                "app_dir": str(initial_app_dir),
                "state_dir": str(state_dir),
                "running_threads": 0,
            },
            shutdown_delay_seconds=0.05,
        )
        stop_b_holder: list = []
        real_run = upgrade_mod.subprocess.run

        def run_with_post_stop_switch(cmd, **kwargs):
            if len(cmd) >= 5 and cmd[4] == "start" and not stop_b_holder:
                if scenario == "stale_source_root":
                    b_app, b_pinned, b_source = wb_dir, False, old_release
                elif scenario == "unpinned_old_bundled_release":
                    b_app, b_pinned, b_source = old_bundled_dir, False, old_release
                elif scenario == "pinned_old_bundled_release":
                    b_app, b_pinned, b_source = old_bundled_dir, True, old_release
                elif scenario == "independent_pinned_dir":
                    b_app, b_pinned, b_source = dev_b_dir, True, dev_b_dir
                else:
                    b_app, b_pinned, b_source = wb_dir, False, new_release
                (state_dir / "launch.json").write_text(
                    json.dumps({"appDir": str(b_app), "appDirPinned": b_pinned, "sourceRoot": str(b_source)}),
                    encoding="utf-8",
                )
                stop_b, stops_b = _start_unix_workbench_listener(
                    socket_path,
                    {
                        "ok": True,
                        "service": "loopx-workbench",
                        "instance_id": "inst-b",
                        "state": "running",
                        "pid": os.getpid(),
                        "parent_pid": 0,
                        "url": "http://127.0.0.1:8796",
                        "app_dir": str(b_app),
                        "state_dir": str(state_dir),
                        "running_threads": 0,
                        "oar_session_owner": "core",
                    },
                )
                stop_b_holder.extend([stop_b, stops_b])
            return real_run(cmd, **kwargs)

        monkeypatch.setattr(upgrade_mod.subprocess, "run", run_with_post_stop_switch)
        monkeypatch.setenv("LOOPX_RELEASES_DIR", str(releases_dir))
        monkeypatch.setenv("WORKBENCH_STATE_DIR", str(state_dir))
        sync_payload = (
            {
                "ok": True,
                "status": "bundled",
                "workbench_dir": str(new_bundled_dir),
                "changes_applied": False,
            }
            if bundled_scenario
            else {
                "ok": True,
                "status": "updated",
                "revision": "a" * 40,
                "workbench_dir": str(wb_dir),
                "changes_applied": True,
            }
        )
        monkeypatch.setattr(
            upgrade_mod,
            "_sync_workbench_for_upgrade",
            lambda *_args, **_kwargs: dict(sync_payload),
        )
        monkeypatch.setattr(
            upgrade_mod,
            "_upgrade_desktop",
            lambda *_args, **_kwargs: {"ok": True, "status": "ready", "readback": {"app_version": "2.0.0"}},
        )
        try:
            result = finish_upgrade(
                {
                    "ok": True,
                    "execute_requested": True,
                    "execution": {
                        "installed_runtime_identity": {
                            "package_version": "2.4.3",
                            "release_id": "20261214T042211Z",
                        }
                    },
                    "desktop_upgrade": {"status": "planned"},
                },
                timeout_seconds=15,
            )
            assert stops_a == [{"path": "/stop", "instance": "inst-a"}]
            assert stop_b_holder, "concurrent instance B was not bound before start"
            assert stop_b_holder[1] == [], f"instance B must never receive /stop: {stop_b_holder[1]}"
            assert "synthetic-do-not-leak" not in json.dumps(result)
            assert result["ok"] is expected_ok
            assert result["upgrade_complete"] is expected_ok
            assert result["workbench_upgrade"]["daemon_restart"] == expected_restart
            assert result["workbench_upgrade"]["status"] == expected_status
            if expected_status == "refresh_required":
                assert result["workbench_upgrade"]["restart_required"] is True
                assert "older runtime" in result["recommended_action"]
                assert "loopx workbench stop && loopx workbench start" in result["recommended_action"]
                md = render_upgrade_markdown(result)
                assert "older runtime" in md
        finally:
            stop_a()
            if stop_b_holder:
                stop_b_holder[0]()


def _start_stub_core_process(*, managed_argv: bool) -> tuple[subprocess.Popen[str], int]:
    """Start a lightweight loopback /healthz server matching Core health checks."""
    import socket as sock_mod
    import time
    import urllib.request

    with sock_mod.socket(sock_mod.AF_INET, sock_mod.SOCK_STREAM) as probe:
        probe.bind(("127.0.0.1", 0))
        port = int(probe.getsockname()[1])

    script = (
        "import http.server\n"
        f"port = {port}\n"
        "class H(http.server.BaseHTTPRequestHandler):\n"
        "    def do_GET(self):\n"
        "        body = b'{\"ok\": true}'\n"
        "        self.send_response(200)\n"
        "        self.send_header('Content-Type', 'application/json')\n"
        "        self.send_header('Content-Length', str(len(body)))\n"
        "        self.end_headers()\n"
        "        self.wfile.write(body)\n"
        "    def log_message(self, *args):\n"
        "        pass\n"
        "srv = http.server.HTTPServer(('127.0.0.1', port), H)\n"
        "srv.serve_forever()\n"
    )
    argv = [sys.executable, "-c", script]
    if managed_argv:
        argv.extend(["-m", "loopx.cli", "chat", "--port", str(port)])
    proc = subprocess.Popen(
        argv,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        text=True,
    )
    deadline = time.monotonic() + 5.0
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            raise RuntimeError(f"stub core process exited early with code {proc.returncode}")
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/healthz", timeout=0.5) as resp:
                if resp.status == 200:
                    return proc, port
        except OSError:
            time.sleep(0.05)
    proc.terminate()
    proc.wait(timeout=5)
    raise RuntimeError("timed out waiting for stub core health endpoint")


@pytest.mark.skipif(sys.platform == "win32", reason="Unix domain sockets test")
@pytest.mark.parametrize(
    "scenario,expected_retry_ok,expected_restart,expected_status",
    [
        ("unpinned_old_bundled_release", False, "stop_timed_out", "stop_timed_out"),
        ("pinned_independent", True, "skipped_different_app_dir", "bundled"),
    ],
)
def test_finish_upgrade_retry_while_workbench_stopping_preserves_incomplete_until_closed(
    tmp_path: Path,
    monkeypatch,
    scenario: str,
    expected_retry_ok: bool,
    expected_restart: str,
    expected_status: str,
):
    import socket as sock_mod
    import tempfile
    from loopx.cli_commands import support_control_upgrade as upgrade_mod

    repo_root = Path(__file__).resolve().parents[1]
    releases_dir = tmp_path / "releases"
    old_release = releases_dir / "20261213T171903Z"
    new_release = releases_dir / "20261214T042211Z"
    (new_release / "scripts").mkdir(parents=True)
    wrapper = new_release / "scripts/loopx"
    start_log = tmp_path / "start-calls.log"
    wrapper.write_text(
        "#!/bin/sh\n"
        f"for arg in \"$@\"; do if [ \"$arg\" = \"start\" ]; then echo \"$*\" >> \"{start_log}\"; fi; done\n"
        f"PYTHONPATH={repo_root} exec {sys.executable} -m loopx.cli \"$@\"\n",
        encoding="utf-8",
    )
    wrapper.chmod(0o755)
    old_bundled_dir = old_release / "apps/workbench"
    new_bundled_dir = new_release / "apps/workbench"
    pinned_dir = tmp_path / "custom-checkout/apps/workbench"
    _make_built_workbench(old_bundled_dir)
    _make_built_workbench(new_bundled_dir)
    _make_built_workbench(pinned_dir)

    running_app_dir = (
        old_bundled_dir if scenario == "unpinned_old_bundled_release" else pinned_dir
    )
    app_dir_pinned = scenario == "pinned_independent"

    with tempfile.TemporaryDirectory(prefix="wb-stopping-", dir="/tmp") as raw_state:
        state_dir = Path(raw_state)
        socket_path = state_dir / "lifecycle.sock"
        (state_dir / "launch.json").write_text(
            json.dumps({
                "appDir": str(running_app_dir),
                "appDirPinned": app_dir_pinned,
                "sourceRoot": str(old_release),
            }),
            encoding="utf-8",
        )
        stop_srv, stop_requests = _start_unix_workbench_listener(
            socket_path,
            {
                "ok": True,
                "service": "loopx-workbench",
                "instance_id": "inst-draining",
                "state": "running",
                "pid": os.getpid(),
                "parent_pid": 0,
                "url": "http://127.0.0.1:8796",
                "app_dir": str(running_app_dir),
                "state_dir": str(state_dir),
                "running_threads": 0,
            },
            shutdown_delay_seconds=None,
        )
        monkeypatch.setenv("LOOPX_RELEASES_DIR", str(releases_dir))
        monkeypatch.setenv("WORKBENCH_STATE_DIR", str(state_dir))
        monkeypatch.setattr(
            upgrade_mod,
            "_sync_workbench_for_upgrade",
            lambda *_args, **_kwargs: {
                "ok": True,
                "status": "bundled",
                "revision": "a" * 40,
                "workbench_dir": str(new_bundled_dir),
                "changes_applied": False,
            },
        )
        monkeypatch.setattr(
            upgrade_mod,
            "_upgrade_desktop",
            lambda *_args, **_kwargs: {"ok": True, "status": "ready", "readback": {"app_version": "2.0.0"}},
        )
        upgrade_input = {
            "ok": True,
            "execute_requested": True,
            "execution": {
                "installed_runtime_identity": {
                    "package_version": "2.4.3",
                    "release_id": "20261214T042211Z",
                }
            },
            "desktop_upgrade": {"status": "planned"},
        }
        core_proc: subprocess.Popen[str] | None = None
        if not expected_retry_ok:
            core_proc, core_port = _start_stub_core_process(managed_argv=True)
            (state_dir / "core.json").write_text(
                json.dumps({
                    "managed": True,
                    "pid": core_proc.pid,
                    "url": f"http://127.0.0.1:{core_port}",
                    "port": core_port,
                    "started_at": "2026-12-14T00:00:00Z",
                    "log": str(state_dir / "core.log"),
                }),
                encoding="utf-8",
            )
        try:
            # First accept one /stop while keeping the listener alive in `stopping` state.
            with sock_mod.socket(sock_mod.AF_UNIX, sock_mod.SOCK_STREAM) as client:
                client.connect(str(socket_path))
                client.sendall(
                    b"POST /stop HTTP/1.1\r\nHost: localhost\r\nx-loopx-instance: inst-draining\r\nConnection: close\r\n\r\n"
                )
                first_resp = client.recv(4096)
            assert b'"state": "stopping"' in first_resp
            assert stop_requests == [{"path": "/stop", "instance": "inst-draining"}]

            # Retry upgrade while the previous stop is still draining.
            result = finish_upgrade(dict(upgrade_input), timeout_seconds=10)
            assert stop_requests == [{"path": "/stop", "instance": "inst-draining"}]
            assert not start_log.exists()
            assert result["ok"] is expected_retry_ok
            assert result["upgrade_complete"] is expected_retry_ok
            assert result["workbench_upgrade"]["ok"] is expected_retry_ok
            assert result["workbench_upgrade"]["daemon_restart"] == expected_restart
            assert result["workbench_upgrade"]["status"] == expected_status
            if not expected_retry_ok:
                assert result["workbench_upgrade"]["restart_required"] is True
                assert "still shutting down" in result["recommended_action"]
                assert "Wait for shutdown" in result["recommended_action"]
                md = render_upgrade_markdown(result)
                assert md.startswith("LoopX upgrade incomplete.")
                assert "LoopX upgrade completed." not in md

                # Stage 2a: Workbench listener exits, and its managed Core is still
                # alive (managed=True) but unresponsive to health probes (reachable=False).
                import signal

                stop_srv()
                assert core_proc is not None and core_proc.poll() is None
                core_proc.send_signal(signal.SIGSTOP)
                paused_status = upgrade_mod._query_workbench_status(
                    wrapper, env=os.environ.copy(), timeout_seconds=10, state_dir=str(state_dir)
                )
                assert paused_status is not None
                assert paused_status["state"] == "stopped"
                assert paused_status["core"]["managed"] is True
                assert paused_status["core"]["reachable"] is False

                while_core_unhealthy = finish_upgrade(dict(upgrade_input), timeout_seconds=10)
                assert while_core_unhealthy["ok"] is False
                assert while_core_unhealthy["upgrade_complete"] is False
                assert while_core_unhealthy["workbench_upgrade"]["ok"] is False
                assert while_core_unhealthy["workbench_upgrade"]["status"] == "stop_timed_out"
                assert while_core_unhealthy["workbench_upgrade"]["daemon_restart"] == "stop_timed_out"
                assert while_core_unhealthy["workbench_upgrade"]["restart_required"] is True
                assert "managed Core" in while_core_unhealthy["workbench_upgrade"]["reason"]
                assert core_proc.poll() is None
                assert not start_log.exists()
                md_unhealthy = render_upgrade_markdown(while_core_unhealthy)
                assert md_unhealthy.startswith("LoopX upgrade incomplete.")
                assert "LoopX upgrade completed." not in md_unhealthy

                # Stage 2b: Managed Core resumes and becomes reachable again (same PID).
                core_proc.send_signal(signal.SIGCONT)
                resumed_status = upgrade_mod._query_workbench_status(
                    wrapper, env=os.environ.copy(), timeout_seconds=10, state_dir=str(state_dir)
                )
                assert resumed_status is not None
                assert resumed_status["state"] == "stopped"
                assert resumed_status["core"]["managed"] is True
                assert resumed_status["core"]["reachable"] is True

                while_core_alive = finish_upgrade(dict(upgrade_input), timeout_seconds=10)
                assert while_core_alive["ok"] is False
                assert while_core_alive["upgrade_complete"] is False
                assert while_core_alive["workbench_upgrade"]["ok"] is False
                assert while_core_alive["workbench_upgrade"]["status"] == "stop_timed_out"
                assert while_core_alive["workbench_upgrade"]["daemon_restart"] == "stop_timed_out"
                assert while_core_alive["workbench_upgrade"]["restart_required"] is True
                assert "managed Core" in while_core_alive["workbench_upgrade"]["reason"]
                assert core_proc.poll() is None
                assert not start_log.exists()
                md_core = render_upgrade_markdown(while_core_alive)
                assert md_core.startswith("LoopX upgrade incomplete.")
                assert "LoopX upgrade completed." not in md_core

                # Stage 3: Managed Core exits; retrying upgrade now completes cleanly.
                core_proc.terminate()
                core_proc.wait(timeout=5)
                recovered = finish_upgrade(dict(upgrade_input), timeout_seconds=10)
                assert recovered["ok"] is True
                assert recovered["upgrade_complete"] is True
                assert recovered["workbench_upgrade"]["daemon_restart"] == "not_running"
                assert stop_requests == [{"path": "/stop", "instance": "inst-draining"}]
                assert render_upgrade_markdown(recovered).startswith("LoopX upgrade completed.")
        finally:
            stop_srv()
            if core_proc is not None and core_proc.poll() is None:
                import signal as _sig

                try:
                    core_proc.send_signal(_sig.SIGCONT)
                except OSError:
                    pass
                core_proc.terminate()
                core_proc.wait(timeout=5)


@pytest.mark.skipif(sys.platform == "win32", reason="Unix domain socket lifecycle listener")
def test_finish_upgrade_completes_when_workbench_stopped_and_only_external_core_reachable(
    tmp_path: Path,
    monkeypatch,
):
    import tempfile
    from loopx.cli_commands import support_control_upgrade as upgrade_mod

    repo_root = Path(__file__).resolve().parents[1]
    releases_dir = tmp_path / "releases"
    old_release = releases_dir / "20261213T171903Z"
    new_release = releases_dir / "20261214T042211Z"
    (new_release / "scripts").mkdir(parents=True)
    wrapper = new_release / "scripts/loopx"
    wrapper.write_text(
        "#!/bin/sh\n"
        f"PYTHONPATH={repo_root} exec {sys.executable} -m loopx.cli \"$@\"\n",
        encoding="utf-8",
    )
    wrapper.chmod(0o755)
    old_bundled_dir = old_release / "apps/workbench"
    new_bundled_dir = new_release / "apps/workbench"
    _make_built_workbench(old_bundled_dir)
    _make_built_workbench(new_bundled_dir)

    external_core, ext_port = _start_stub_core_process(managed_argv=False)
    try:
        with tempfile.TemporaryDirectory(prefix="wb-ext-core-", dir="/tmp") as raw_state:
            state_dir = Path(raw_state)
            (state_dir / "launch.json").write_text(
                json.dumps({
                    "appDir": str(old_bundled_dir),
                    "appDirPinned": False,
                    "sourceRoot": str(old_release),
                }),
                encoding="utf-8",
            )
            (state_dir / ".env").write_text(
                f"LOOPX_WORKBENCH_LOOPX_CORE_URL=http://127.0.0.1:{ext_port}\n",
                encoding="utf-8",
            )
            monkeypatch.setenv("LOOPX_RELEASES_DIR", str(releases_dir))
            monkeypatch.setenv("WORKBENCH_STATE_DIR", str(state_dir))
            monkeypatch.setattr(
                upgrade_mod,
                "_sync_workbench_for_upgrade",
                lambda *_args, **_kwargs: {
                    "ok": True,
                    "status": "bundled",
                    "revision": "a" * 40,
                    "workbench_dir": str(new_bundled_dir),
                    "changes_applied": False,
                },
            )
            monkeypatch.setattr(
                upgrade_mod,
                "_upgrade_desktop",
                lambda *_args, **_kwargs: {"ok": True, "status": "ready", "readback": {"app_version": "2.0.0"}},
            )
            result = finish_upgrade(
                {
                    "ok": True,
                    "execute_requested": True,
                    "execution": {
                        "installed_runtime_identity": {
                            "package_version": "2.4.3",
                            "release_id": "20261214T042211Z",
                        }
                    },
                    "desktop_upgrade": {"status": "planned"},
                },
                timeout_seconds=10,
            )
            assert result["ok"] is True
            assert result["upgrade_complete"] is True
            assert result["workbench_upgrade"]["daemon_restart"] == "not_running"
            assert external_core.poll() is None
            assert render_upgrade_markdown(result).startswith("LoopX upgrade completed.")
    finally:
        if external_core.poll() is None:
            external_core.terminate()
            external_core.wait(timeout=5)
