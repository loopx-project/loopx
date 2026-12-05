"""Compose the existing installer and native App updater without taking ownership.

This is an installation/process adapter. Package-manager policy stays in
self_update; signature verification, App replacement and service qualification
stay in the native updater. No App is installed on a CLI-only machine.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
import plistlib
import subprocess
import sys
import time
from typing import Any
import uuid
from collections.abc import Callable

from ..desktop_installation import desktop_installation_status
from ..self_update import UpdateAction, build_update_plan, collect_doctor

APP_IDENTIFIER = "io.loopx.control-plane"


def _applications() -> tuple[Path, ...]:
    return (
        (Path("/Applications/LoopX.app"), Path.home() / "Applications/LoopX.app")
        if sys.platform == "darwin"
        else ()
    )


def desktop_upgrade_plan(
    ref: str | None,
    *,
    cli_source_revision: str | None = None,
) -> dict[str, Any]:
    apps = [app for app in _applications() if app.exists()]
    if not apps:
        return {"ok": True, "status": "not_installed", "changes_applied": False}
    if len(apps) != 1:
        return {
            "ok": False,
            "status": "ambiguous_installation",
            "changes_applied": False,
            "reason": "Multiple LoopX Apps are installed. Keep one installation before upgrading.",
        }
    app = apps[0]
    try:
        info = plistlib.loads((app / "Contents/Info.plist").read_bytes())
        if info.get("CFBundleIdentifier") != APP_IDENTIFIER:
            raise ValueError("unexpected App identifier")
        evidence = desktop_installation_status(
            cli_source_revision, applications=(app,)
        )["apps"][0]
        version = evidence["app_version"]
        if not version or not evidence["bundled_source_revision"]:
            raise ValueError("App version or bundled runtime identity is unavailable")
    except (OSError, ValueError, plistlib.InvalidFileException) as error:
        return {
            "ok": False,
            "status": "invalid_installation",
            "changes_applied": False,
            "reason": str(error),
        }
    channel = (
        ref
        if ref in {"main", "stable"}
        else "main"
        if "-main." in version
        else "stable"
    )
    return {
        "ok": True,
        "status": "planned",
        "changes_applied": False,
        "application": str(app),
        "channel": channel,
        # A protected installation retains the existing interactive native
        # authorization path. Preparation must not remove that capability.
        "preparation_supported": (
            info.get("LoopXUpgradePreparation") == 1 and os.access(app.parent, os.W_OK)
        ),
        **evidence,
        "reason": "The native App verifies its signed channel update, restarts and qualifies both services.",
    }


def build_upgrade_plan(
    *,
    repo: str | None = None,
    ref: str | None = None,
    archive_url: str | None = None,
    action: UpdateAction = UpdateAction.APPLY,
    doctor_payload: dict[str, Any] | None = None,
    registry_path: Path | None = None,
    runtime_root: str | None = None,
    build_from_source: bool = False,
    allow_downgrade: bool = False,
) -> dict[str, Any]:
    doctor = (
        doctor_payload
        if doctor_payload is not None
        else collect_doctor(
            registry_path=registry_path,
            runtime_root_override=runtime_root,
        )
    )
    explicit_repo = repo or os.environ.get("LOOPX_REPO")
    explicit_ref = ref or os.environ.get("LOOPX_REF")
    # Pass only explicit user/env overrides into build_update_plan so archive
    # snapshots inherit manifest_source_repo/ref with ref_source="installed_manifest"
    # rather than being misclassified as explicit overrides.
    payload = build_update_plan(
        repo=explicit_repo,
        ref=explicit_ref,
        archive_url=archive_url,
        action=action,
        doctor_payload=doctor,
        registry_path=registry_path,
        runtime_root=runtime_root,
        build_from_source=build_from_source,
        allow_downgrade=allow_downgrade,
        resolve_remote=doctor_payload is None,
    )
    desktop_ref = (
        payload.get("source", {}).get("ref")
        if (explicit_ref or doctor.get("package", {}).get("release_root"))
        else None
    )
    service_identity = doctor.get("service_runtime_identity")
    cli_source_revision = (
        service_identity.get("source_revision")
        if isinstance(service_identity, dict)
        and isinstance(service_identity.get("source_revision"), str)
        else None
    )
    desktop = desktop_upgrade_plan(
        desktop_ref,
        cli_source_revision=cli_source_revision,
    )
    payload["desktop_upgrade"] = desktop
    next_action = payload.get("next_action", {})
    command = next_action.get("command")
    if isinstance(command, str):
        next_action["command"] = command.replace(
            "loopx update apply", "loopx upgrade", 1
        )
    if (
        explicit_ref
        and payload["install_lifecycle"]["owner"] == "python_package_manager"
    ):
        payload["ok"] = False
        payload["plan"]["apply_supported"] = False
        payload["recommended_action"] = (
            "This installation belongs to its Python package manager; --ref cannot switch it to a Git archive."
        )
    if not desktop["ok"]:
        payload["ok"] = False
        payload["plan"]["apply_supported"] = False
        payload["recommended_action"] = desktop["reason"]
    return payload


def _receipt_directory() -> Path:
    return Path.home() / "Library/Application Support" / APP_IDENTIFIER / "upgrades"


def _running_receipt(receipt: dict[str, Any]) -> bool:
    pid = receipt.get("pid")
    if type(pid) is not int or pid <= 1:
        return False
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def _restart_app(
    app: Path, request_id: str, channel: str, timeout_seconds: int,
    *, target: str | None = None,
) -> None:
    # AppleScript receives the path as an argv value, never interpolated code.
    # Quit is asynchronous. Keep the bounded wait in the same normal App
    # lifecycle so a replacement cannot lose its request to the old instance.
    subprocess.run(
        [
            "/usr/bin/osascript",
            "-e",
            "on run argv\n if application (item 1 of argv) is running then\n"
            " tell application (item 1 of argv) to quit\n"
            " repeat while application (item 1 of argv) is running\n"
            " delay 0.1\n end repeat\n end if\nend run",
            str(app),
        ],
        check=True,
        capture_output=True,
        timeout=min(timeout_seconds, 30),
    )
    # A running QA/copy can share the bundle id. LaunchServices must start
    # this installation after quit, rather than activate that other process.
    launch = ["/usr/bin/open", "-n", "-a", str(app)]
    if os.environ.get("LOOPX_BIN"):
        launch += ["--env", f"LOOPX_BIN={os.environ['LOOPX_BIN']}"]
    subprocess.run(
        [
            *launch,
            "--args",
            f"--loopx-upgrade-request={request_id}",
            f"--loopx-upgrade-channel={channel}",
            *([f"--loopx-upgrade-target={target}"] if target else []),
        ],
        check=True,
        capture_output=True,
        timeout=min(timeout_seconds, 30),
    )


def _upgrade_desktop(
    plan: dict[str, Any],
    timeout_seconds: int,
    *,
    cli_source_revision: str | None = None,
    progress: Callable[[str], None] = lambda _stage: None,
) -> dict[str, Any]:
    app = Path(plan["application"])
    request_id = uuid.uuid4().hex
    receipt = _receipt_directory() / f"{request_id}.json"
    started = time.monotonic()
    last = None
    last_phase: str | None = None
    try:
        target = None
        if plan.get("preparation_supported"):
            info = plistlib.loads((app / "Contents/Info.plist").read_bytes())
            executable = info.get("CFBundleExecutable", "")
            if (not isinstance(executable, str) or not executable or executable in {".", ".."}
                    or Path(executable).name != executable):
                raise ValueError("invalid native upgrade executable")
            progress("Preparing signed App update")
            prepared = subprocess.run(
                [str(app / "Contents/MacOS" / executable),
                 "--loopx-upgrade-prepare", f"--loopx-upgrade-request={request_id}",
                 f"--loopx-upgrade-channel={plan['channel']}"],
                capture_output=True, text=True, encoding="utf-8", timeout=timeout_seconds,
            )
            result = json.loads(prepared.stdout)
            target = result.get("target") if isinstance(result, dict) else None
            if (not isinstance(result, dict) or prepared.returncode != 0 or result.get("ok") is not True
                    or result.get("channel") != plan["channel"]
                    or not isinstance(target, str) or not target or len(target) > 128
                    or any(c not in "0123456789abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ.-+" for c in target)):
                return {**plan, "ok": False, "status": "preparation_failed",
                        "changes_applied": False,
                        "reason": "Native App preparation failed; the running App was not restarted."}
        remaining = timeout_seconds - (time.monotonic() - started)
        if remaining <= 0:
            raise subprocess.TimeoutExpired("native upgrade preparation", timeout_seconds)
        progress("Restarting App to apply update and verify services")
        if target is None:
            _restart_app(app, request_id, plan["channel"], remaining)
        else:
            _restart_app(app, request_id, plan["channel"], remaining, target=target)
        while time.monotonic() - started < timeout_seconds:
            try:
                if receipt.stat().st_size <= 16 * 1024:
                    candidate = json.loads(receipt.read_text(encoding="utf-8"))
                    if (
                        isinstance(candidate, dict)
                        and candidate.get("request_id") == request_id
                        and candidate.get("channel") == plan["channel"]
                    ):
                        last = candidate
            except (OSError, ValueError):
                pass
            if last:
                phase = last.get("phase")
                if isinstance(phase, str) and phase and phase != last_phase:
                    last_phase = phase
                    progress(f"Verifying App readiness ({phase})")
                if phase in {
                    "error",
                    "service_error",
                    "runtime_required",
                    "runtime_pairing_required",
                }:
                    return {
                        **plan,
                        "ok": False,
                        "status": "failed",
                        "readback": last,
                        "changes_applied": last.get("app_version")
                        != plan["app_version"],
                    }
                if (
                    phase == "ready"
                    and (target is None or last.get("app_version") == target)
                    and last.get("update_checked") is True
                    and _running_receipt(last)
                    and isinstance(last.get("runtime_identity"), dict)
                ):
                    observed = desktop_installation_status(
                        cli_source_revision, applications=(app,)
                    )["apps"]
                    if (
                        observed
                        and observed[0]["app_version"] == last.get("app_version")
                        and observed[0]["bundled_source_revision"]
                        == last.get("bundled_source_revision")
                    ):
                        return {
                            **plan,
                            **observed[0],
                            "ok": True,
                            "status": "ready",
                            "readback": last,
                            "changes_applied": (
                                last["app_version"] != plan["app_version"]
                                or (
                                    last.get("bundled_source_revision") is not None
                                    and last.get("bundled_source_revision")
                                    != plan.get("bundled_source_revision")
                                )
                            ),
                        }
            time.sleep(0.5)
        return {
            **plan,
            "ok": False,
            "status": "readback_timeout",
            "readback": last,
            "reason": "App update/readiness could not be verified. Older Apps need a build with upgrade readback; inspect Recovery & updates.",
        }
    finally:
        receipt.unlink(missing_ok=True)
        # Only this request's disposable, signed archive; never another
        # window's automatic cache or an installation/recovery journal.
        if plan.get("preparation_supported"):
            import shutil
            shutil.rmtree(receipt.with_suffix(".prepared"), ignore_errors=True)


def finish_upgrade(
    payload: dict[str, Any],
    *,
    timeout_seconds: int,
    progress: Callable[[str], None] = lambda _stage: None,
) -> dict[str, Any]:
    identity = payload.get("execution", {}).get("installed_runtime_identity", {})
    if payload.get("ok") and not identity:
        payload["ok"] = False
        payload["upgrade_complete"] = False
        payload["recommended_action"] = (
            "CLI install finished but its runtime identity could not be read back. Run `loopx doctor --installation-only`."
        )
    desktop = payload["desktop_upgrade"]
    if payload.get("execution", {}).get("activation_pending"):
        payload["desktop_upgrade"] = {
            **desktop,
            "status": "skipped_service_activation_pending",
        }
        payload["upgrade_complete"] = False
        payload["ok"] = False
        return payload
    if desktop["status"] == "not_installed":
        payload["ok"] = bool(
            payload.get("ok") and payload.get("upgrade_complete", payload.get("ok"))
        )
        return payload
    execution = payload.get("execution", {})
    runtime_ready = payload.get("ok") or (
        execution.get("install_returncode") == 0
        and execution.get("doctor_returncode") == 0
    )
    if not runtime_ready:
        payload["desktop_upgrade"] = {
            **desktop,
            "status": "skipped_runtime_update_failed",
        }
        return payload
    cli_source_revision = (
        identity.get("source_revision")
        if isinstance(identity, dict)
        and isinstance(identity.get("source_revision"), str)
        else None
    )
    try:
        desktop = _upgrade_desktop(
            desktop,
            timeout_seconds,
            cli_source_revision=cli_source_revision,
            progress=progress,
        )
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        desktop = {
            **desktop,
            "ok": False,
            "status": "failed",
            "reason": type(error).__name__,
        }
    payload["desktop_upgrade"] = desktop
    payload["changes_applied"] = bool(
        payload.get("changes_applied") or desktop.get("changes_applied")
    )
    payload["upgrade_complete"] = (
        payload.get("upgrade_complete", payload.get("ok")) and desktop["ok"]
    )
    payload["ok"] = bool(payload.get("ok") and payload["upgrade_complete"])
    if not desktop["ok"]:
        payload["recommended_action"] = (
            "CLI installation completed; App upgrade is incomplete. Inspect Recovery & updates, then retry `loopx upgrade`."
        )
        payload["next_action"] = {
            "kind": "review_or_rollback",
            "command": "loopx upgrade",
            "mutating": True,
            "requires_explicit_approval": True,
            "reason": payload["recommended_action"],
        }
    return payload


def render_upgrade_markdown(payload: dict[str, Any]) -> str:
    from ..self_update import render_update_plan_markdown

    desktop = payload.get("desktop_upgrade", {})
    if not payload.get("execute_requested"):
        return (
            render_update_plan_markdown(payload)
            + f"\n- Desktop App: `{desktop.get('status')}`\n"
        )
    identity = payload.get("execution", {}).get("installed_runtime_identity", {})
    readback = desktop.get("readback") or {}
    lines = [
        "LoopX upgrade completed."
        if payload.get("ok")
        else "LoopX upgrade incomplete.",
        "",
        f"- CLI: {identity.get('package_version', 'unverified')} @ {identity.get('source_revision') or 'revision unavailable'}",
        f"- App: {desktop.get('status', 'not checked')}"
        + (
            f" · {readback['app_version']} · services ready"
            if desktop.get("status") == "ready"
            else ""
        ),
    ]
    if not payload.get("ok"):
        lines.append(
            f"- Next: {payload.get('recommended_action') or payload.get('error')}"
        )
        if readback.get("details", {}).get("code"):
            lines.append(f"- App error: {readback['details']['code']}")
    return "\n".join(lines) + "\n"
