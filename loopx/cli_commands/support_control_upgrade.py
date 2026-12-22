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
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
from typing import Any
import uuid
from collections.abc import Callable
from http.client import HTTPException

from ..capabilities.issue_fix.github_public import _REPO_PATTERN
from ..desktop_installation import desktop_installation_status
from ..self_update import UpdateAction, build_update_plan, collect_doctor
from .update_artifact import atomic_json, read_update_bytes
from .workbench_build import RECEIPT, standalone_evidence, standalone_matches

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
        if explicit_ref or (
            doctor.get("package", {}).get("release_root")
            and doctor.get("install_freshness", {}).get("manifest_source_ref")
        )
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


_DESKTOP_RECEIPT_PROGRESS_STAGES: dict[str, str] = {
    "checking": "Checking LoopX Desktop App update",
    "checking_update": "Checking LoopX Desktop App update",
    "downloading": "Downloading LoopX Desktop App update",
    "installing": "Installing LoopX Desktop App update",
    "applying": "Installing LoopX Desktop App update",
    "starting_services": "Verifying LoopX Desktop App services",
    "verifying_services": "Verifying LoopX Desktop App services",
}


def _upgrade_desktop(
    plan: dict[str, Any],
    timeout_seconds: int,
    progress: Callable[[str], None] = lambda _stage: None,
    *,
    cli_source_revision: str | None = None,
) -> dict[str, Any]:
    app = Path(plan["application"])
    request_id = uuid.uuid4().hex
    receipt = _receipt_directory() / f"{request_id}.json"
    started = time.monotonic()
    last = None
    last_stage: str | None = None
    post_restart = False
    progress_error: OSError | None = None

    def emit_stage(stage: str) -> None:
        nonlocal last_stage, progress_error
        if stage != last_stage:
            last_stage = stage
            if post_restart:
                try:
                    progress(stage)
                except OSError as exc:
                    if progress_error is None:
                        progress_error = exc
            else:
                progress(stage)

    def with_progress_error(result: dict[str, Any]) -> dict[str, Any]:
        if progress_error is None:
            return result
        return {**result, "progress_error": type(progress_error).__name__}

    try:
        target = None
        if plan.get("preparation_supported"):
            emit_stage("Preparing LoopX Desktop App update")
            info = plistlib.loads((app / "Contents/Info.plist").read_bytes())
            executable = info.get("CFBundleExecutable", "")
            if (not isinstance(executable, str) or not executable or executable in {".", ".."}
                    or Path(executable).name != executable):
                raise ValueError("invalid native upgrade executable")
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
        emit_stage("Restarting LoopX Desktop App")
        if target is None:
            _restart_app(app, request_id, plan["channel"], remaining)
        else:
            _restart_app(app, request_id, plan["channel"], remaining, target=target)
        post_restart = True
        emit_stage("Verifying LoopX Desktop App services")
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
                if isinstance(phase, str) and phase in _DESKTOP_RECEIPT_PROGRESS_STAGES:
                    emit_stage(_DESKTOP_RECEIPT_PROGRESS_STAGES[phase])
                if phase in {
                    "error",
                    "service_error",
                    "runtime_required",
                    "runtime_pairing_required",
                }:
                    return with_progress_error({
                        **plan,
                        "ok": False,
                        "status": "failed",
                        "readback": last,
                        "changes_applied": last.get("app_version")
                        != plan["app_version"],
                    })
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
                        return with_progress_error({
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
                        })
            time.sleep(0.5)
        return with_progress_error({
            **plan,
            "ok": False,
            "status": "readback_timeout",
            "readback": last,
            "reason": "App update/readiness could not be verified. Older Apps need a build with upgrade readback; inspect Recovery & updates.",
        })
    finally:
        receipt.unlink(missing_ok=True)
        # Only this request's disposable, signed archive; never another
        # window's automatic cache or an installation/recovery journal.
        if plan.get("preparation_supported"):
            import shutil
            shutil.rmtree(receipt.with_suffix(".prepared"), ignore_errors=True)


def _is_full_git_sha(value: Any) -> bool:
    return isinstance(value, str) and bool(re.fullmatch(r"[0-9a-f]{40}", value))


def _workbench_ready(app_dir: Path) -> bool:
    return (
        (app_dir / "packages/daemon/package.json").is_file()
        and (app_dir / "packages/daemon/dist/index.js").is_file()
        and (app_dir / "packages/daemon/dist/workbench-lifecycle.js").is_file()
        and (app_dir / "packages/web/dist/index.html").is_file()
        and (app_dir / "node_modules").is_dir()
    )


def _checkout_revision(home: Path) -> str:
    return subprocess.run(
        ["git", "-C", str(home), "rev-parse", "HEAD"], check=True,
        capture_output=True, text=True, encoding="utf-8", timeout=15,
    ).stdout.strip()


def _workbench_home() -> Path:
    configured = os.environ.get("LOOPX_WORKBENCH_HOME", "").strip()
    if configured:
        return Path(configured).expanduser()
    return Path.home() / ".local/share/loopx-workbench"


def _installed_release_root(payload: dict[str, Any]) -> Path | None:
    release_id = payload.get("execution", {}).get("installed_runtime_identity", {}).get("release_id")
    if isinstance(release_id, str) and release_id:
        releases_dir = Path(
            os.environ.get("LOOPX_RELEASES_DIR") or (Path.home() / ".local/share/loopx/releases")
        ).expanduser()
        candidate = releases_dir / release_id
        if candidate.is_dir():
            return candidate
    return None


def _workbench_installer_progress_stage(line: str) -> str | None:
    """Map raw Workbench installer output to public-safe milestone labels."""
    stripped = line.strip()
    if not stripped:
        return None
    if stripped == "==> Checking what LoopX Workbench needs":
        return "Checking LoopX Workbench prerequisites"
    if stripped.startswith("==> Getting "):
        return "Fetching LoopX Workbench source"
    if stripped == "==> Installing dependencies and building":
        return "Installing LoopX Workbench dependencies"
    if stripped.startswith("==> Building") or (
        stripped.startswith("> ") and "build" in stripped.lower()
    ):
        return "Building LoopX Workbench"
    if stripped.startswith("==> Settings in "):
        return "Finalizing LoopX Workbench configuration"
    return None


def _run_workbench_installer(
    cmd: list[str],
    *,
    env: dict[str, str],
    timeout_seconds: int,
    progress: Callable[[str], None],
) -> int:
    """Run apps/workbench/install.sh while forwarding sanitized milestone stages."""
    import codecs

    popen_kwargs: dict[str, Any] = {"start_new_session": True} if os.name != "nt" else {}
    proc = subprocess.Popen(
        cmd,
        env=env,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        **popen_kwargs,
    )
    last_stage: str | None = None

    def _emit_line(line: str) -> None:
        nonlocal last_stage
        stage = _workbench_installer_progress_stage(line)
        if stage and stage != last_stage:
            last_stage = stage
            progress(stage)

    def _terminate_child() -> None:
        try:
            if os.name != "nt":
                os.killpg(proc.pid, signal.SIGKILL)
            else:
                proc.kill()
        except OSError:
            pass

    deadline = time.monotonic() + timeout_seconds
    timed_out = False
    returncode: int | None = None
    timer: threading.Timer | None = None
    win_timed_out = threading.Event()
    selector = None
    try:
        if os.name != "nt" and proc.stdout is not None:
            import selectors

            fd = proc.stdout.fileno()
            decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")
            pending = ""
            selector = selectors.DefaultSelector()
            selector.register(fd, selectors.EVENT_READ)
            while True:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    timed_out = True
                    break
                if not selector.select(timeout=remaining):
                    timed_out = True
                    break
                chunk = os.read(fd, 4096)
                if not chunk:
                    pending += decoder.decode(b"", final=True)
                    if pending:
                        _emit_line(pending)
                    break
                pending += decoder.decode(chunk, final=False)
                while "\n" in pending:
                    line, pending = pending.split("\n", 1)
                    _emit_line(line)
        else:
            def _kill_on_timeout() -> None:
                win_timed_out.set()
                _terminate_child()

            timer = threading.Timer(timeout_seconds, _kill_on_timeout)
            timer.daemon = True
            timer.start()
            if proc.stdout is not None:
                decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")
                pending = ""
                while True:
                    chunk = proc.stdout.read(4096)
                    if not chunk:
                        pending += decoder.decode(b"", final=True)
                        if pending:
                            _emit_line(pending)
                        break
                    pending += decoder.decode(chunk, final=False)
                    while "\n" in pending:
                        line, pending = pending.split("\n", 1)
                        _emit_line(line)
            if win_timed_out.is_set():
                timed_out = True
        if not timed_out:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                timed_out = True
            else:
                try:
                    returncode = proc.wait(timeout=remaining)
                except subprocess.TimeoutExpired:
                    timed_out = True
    finally:
        if timer is not None:
            timer.cancel()
        if selector is not None:
            try:
                selector.close()
            except OSError:
                pass
        if timed_out or proc.poll() is None:
            _terminate_child()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                pass
        if proc.stdout is not None:
            try:
                proc.stdout.close()
            except OSError:
                pass
    if timed_out or returncode is None:
        raise subprocess.TimeoutExpired(cmd, timeout_seconds)
    return returncode


def _sync_workbench_for_upgrade(
    payload: dict[str, Any],
    *,
    timeout_seconds: int,
    progress: Callable[[str], None] = lambda _stage: None,
) -> dict[str, Any]:
    """Ensure a built Workbench matches the upgraded CLI revision when Desktop App is present.

    Prebuilt CLI runtime archives cannot run npm during CLI installation, while
    LoopX Desktop defaults to Workbench. When the upgraded CLI release does not
    already ship a built apps/workbench, install or update the standalone
    Workbench checkout at the exact verified commit SHA (never an unpinned ref),
    preserving any explicit LOOPX_WORKBENCH_DIR or uncommitted local edits.
    """
    explicit_dir = os.environ.get("LOOPX_WORKBENCH_DIR", "").strip()
    if explicit_dir:
        app_dir = Path(explicit_dir).expanduser()
        return {
            "ok": _workbench_ready(app_dir),
            "status": "explicit_ready" if _workbench_ready(app_dir) else "explicit_unbuilt",
            "workbench_dir": str(app_dir),
            "changes_applied": False,
        }
    release_root = _installed_release_root(payload)
    if release_root and _workbench_ready(release_root / "apps/workbench"):
        return {
            "ok": True,
            "status": "bundled",
            "workbench_dir": str(release_root / "apps/workbench"),
            "changes_applied": False,
        }
    identity = payload.get("execution", {}).get("installed_runtime_identity", {})
    revision = identity.get("source_revision")
    if not _is_full_git_sha(revision):
        return {
            "ok": True,
            "status": "skipped_no_source_revision",
            "changes_applied": False,
        }
    home = _workbench_home()
    app_dir = home / "apps/workbench"
    if app_dir.is_dir() and (home / ".git").exists():
        dirty = subprocess.run(
            ["git", "-C", str(home), "status", "--porcelain"],
            capture_output=True, text=True, encoding="utf-8", timeout=15,
        )
        dirty.check_returncode()
        # A previous installer may have switched Git before npm failed.
        # Preserve edits without letting their presence vouch for stale files.
        verified = (_checkout_revision(home) == revision and _workbench_ready(app_dir)
                    and standalone_matches(app_dir, revision))
        if dirty.stdout.strip():
            return {
                "ok": verified,
                "status": "preserved_local_edits",
                "workbench_dir": str(app_dir),
                "changes_applied": False,
            }
        if verified:
            return {
                "ok": True,
                "status": "current",
                "revision": revision,
                "workbench_dir": str(app_dir),
                "changes_applied": False,
            }
    if not all(shutil.which(tool) for tool in ("git", "node", "npm")):
        return {
            "ok": False,
            "status": "prerequisites_missing",
            "changes_applied": False,
            "reason": "git, node, and npm are required to install or update standalone Workbench",
        }
    repo = payload.get("source", {}).get("repo") or "loopx-project/loopx"
    if not isinstance(repo, str) or not _REPO_PATTERN.fullmatch(repo):
        repo = "loopx-project/loopx"
    installer_url = f"https://raw.githubusercontent.com/{repo}/{revision}/apps/workbench/install.sh"
    progress("Installing or updating LoopX Workbench for Desktop App")
    with tempfile.TemporaryDirectory(prefix="loopx-workbench-upgrade-") as tmp:
        installer_path = Path(tmp) / "install.sh"
        installer_path.write_bytes(read_update_bytes(installer_url, timeout=min(timeout_seconds, 30)))
        env = {
            **os.environ,
            "LOOPX_WORKBENCH_HOME": str(home),
            "LOOPX_WORKBENCH_REPO": f"https://github.com/{repo}.git",
            "LOOPX_WORKBENCH_REF": revision,
            "LOOPX_WORKBENCH_RELEASE_BUILD": "1",
        }
        returncode = _run_workbench_installer(
            ["bash", str(installer_path), "--no-service"],
            env=env,
            timeout_seconds=timeout_seconds,
            progress=progress,
        )
    if (returncode != 0 or not _workbench_ready(app_dir)
            or not (home / ".git").is_dir() or _checkout_revision(home) != revision):
        return {
            "ok": False,
            "status": "failed",
            "revision": revision,
            "workbench_dir": str(app_dir),
            "changes_applied": False,
            "returncode": returncode,
        }
    # The installer records the checkout revision before npm runs to protect
    # local commits. Only a completed build can supply a reusable receipt.
    evidence = standalone_evidence(app_dir, revision)
    if _checkout_revision(home) != revision:
        raise ValueError("Workbench checkout changed during build verification")
    atomic_json(home / ".git" / RECEIPT, evidence)
    return {
        "ok": True,
        "status": "updated",
        "revision": revision,
        "workbench_dir": str(app_dir),
        "changes_applied": True,
    }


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
        workbench = _sync_workbench_for_upgrade(
            payload, timeout_seconds=timeout_seconds, progress=progress
        )
    except (OSError, ValueError, HTTPException, subprocess.SubprocessError) as error:
        workbench = {
            "ok": False,
            "status": "failed",
            "changes_applied": False,
            "reason": type(error).__name__,
        }
    payload["workbench_upgrade"] = workbench
    try:
        progress(
            "Preparing App update before restart; then verifying native service readiness"
        )
        desktop = _upgrade_desktop(desktop, timeout_seconds, progress, cli_source_revision=cli_source_revision)
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        desktop = {
            **desktop,
            "ok": False,
            "status": "failed",
            "reason": type(error).__name__,
        }
    payload["desktop_upgrade"] = desktop
    payload["changes_applied"] = bool(
        payload.get("changes_applied") or workbench.get("changes_applied") or desktop.get("changes_applied")
    )
    previous_complete = payload.get("upgrade_complete", payload.get("ok")) is True
    workbench_ready = workbench.get("ok") is True
    payload["upgrade_complete"] = previous_complete and workbench_ready and desktop["ok"] is True
    payload["ok"] = bool(payload.get("ok") and payload["upgrade_complete"])
    if not previous_complete and payload.get("next_action"):
        # A pending host prompt or runtime decision still owns recovery even
        # when both downstream surfaces fail. Keep their individual readbacks.
        return payload
    if not desktop["ok"]:
        payload["recommended_action"] = (
            "CLI installation completed. App upgrade is incomplete. Inspect Recovery & updates, then retry `loopx upgrade`."
        )
    elif previous_complete and not workbench_ready:
        # Keep an earlier prompt or runtime recovery action when more than one stage failed.
        if workbench.get("status") == "preserved_local_edits":
            action = ("Save your Workbench edits and restore a clean checkout, "
                      "or set LOOPX_WORKBENCH_DIR to an intentionally built local copy.")
        elif workbench.get("status") == "explicit_unbuilt":
            action = "Build the selected Workbench checkout without discarding local edits."
        elif workbench.get("status") == "prerequisites_missing":
            action = "Install Git, Node.js and npm for Workbench."
        else:
            action = "Check the Workbench installation and build requirements."
        payload["recommended_action"] = f"{action} Then retry the same `loopx upgrade` command."
    else:
        return payload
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
    if workbench := payload.get("workbench_upgrade"):
        lines.append(f"- Workbench: {workbench.get('status', 'not checked')}")
    if not payload.get("ok"):
        lines.append(
            f"- Next: {payload.get('recommended_action') or payload.get('error')}"
        )
        if readback.get("details", {}).get("code"):
            lines.append(f"- App error: {readback['details']['code']}")
    return "\n".join(lines) + "\n"
