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
from urllib.parse import urlparse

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


def desktop_upgrade_plan(ref: str | None) -> dict[str, Any]:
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
        evidence = desktop_installation_status(None, applications=(app,))["apps"][0]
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
    freshness = doctor.get("install_freshness", {})
    selected_repo = repo or os.environ.get("LOOPX_REPO")
    selected_ref = ref or os.environ.get("LOOPX_REF")
    # Only archive snapshots have a source channel. pip/pipx stay with their
    # owning package index, and a pinned snapshot stays pinned.
    if doctor.get("package", {}).get("release_root"):
        selected_repo = selected_repo or freshness.get("manifest_source_repo")
        selected_ref = selected_ref or freshness.get("manifest_source_ref")
    payload = build_update_plan(
        repo=selected_repo,
        ref=selected_ref,
        archive_url=archive_url,
        action=action,
        doctor_payload=doctor,
        registry_path=registry_path,
        runtime_root=runtime_root,
        build_from_source=build_from_source,
        allow_downgrade=allow_downgrade,
        resolve_remote=doctor_payload is None,
    )
    desktop = desktop_upgrade_plan(payload.get("source", {}).get("ref") if selected_ref else selected_ref)
    payload["desktop_upgrade"] = desktop
    next_action = payload.get("next_action", {})
    command = next_action.get("command")
    if isinstance(command, str):
        next_action["command"] = command.replace(
            "loopx update apply", "loopx upgrade", 1
        )
    if (
        selected_ref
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


_UPDATE_WORKER_ENV_VARS = (
    "LOOPX_UPDATE_OPERATION_ID",
    "LOOPX_UPDATE_STATUS_PATH",
    "LOOPX_UPDATE_WORKER",
)


def _sanitized_child_env(env: dict[str, str] | None = None) -> dict[str, str]:
    """Strip background update-worker variables before launching long-lived children."""
    cleaned = dict(os.environ if env is None else env)
    for key in _UPDATE_WORKER_ENV_VARS:
        cleaned.pop(key, None)
    return cleaned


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
        env=_sanitized_child_env(),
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
                    last.get("phase") == "ready"
                    and (target is None or last.get("app_version") == target)
                    and last.get("update_checked") is True
                    and _running_receipt(last)
                    and isinstance(last.get("runtime_identity"), dict)
                ):
                    observed = desktop_installation_status(None, applications=(app,))[
                        "apps"
                    ]
                    if (
                        observed
                        and observed[0]["app_version"] == last.get("app_version")
                        and observed[0]["bundled_source_revision"]
                        == last.get("bundled_source_revision")
                    ):
                        return with_progress_error({
                            **plan,
                            "ok": True,
                            "status": "ready",
                            "readback": last,
                            "changes_applied": last["app_version"]
                            != plan["app_version"],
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


def _installed_cli_wrapper(payload: dict[str, Any]) -> Path | None:
    release_root = _installed_release_root(payload)
    if release_root is None:
        return None
    wrapper = release_root / "scripts/loopx"
    return wrapper if wrapper.is_file() else None


def _parse_json_object(text: str) -> dict[str, Any] | None:
    try:
        parsed = json.loads(text)
    except ValueError:
        return None
    return parsed if isinstance(parsed, dict) else None


def _read_workbench_launch_record(state_dir: str | None) -> dict[str, Any]:
    if not isinstance(state_dir, str) or not state_dir.strip():
        return {}
    launch_path = Path(state_dir) / "launch.json"
    try:
        if launch_path.stat().st_size > 64 * 1024:
            return {}
        parsed = _parse_json_object(launch_path.read_text(encoding="utf-8"))
    except OSError:
        return {}
    return parsed or {}


def _path_is_within(path: Path, parent: Path) -> bool:
    try:
        path.relative_to(parent)
        return True
    except ValueError:
        return False


def _managed_core_port(status: dict[str, Any]) -> int | None:
    core = status.get("core")
    if not isinstance(core, dict) or core.get("managed") is not True:
        return None
    url = core.get("url")
    if not isinstance(url, str) or not url:
        return None
    try:
        port = urlparse(url).port
    except ValueError:
        return None
    return port if type(port) is int and 1 <= port <= 65535 else None


def _query_workbench_status(
    wrapper: Path,
    *,
    env: dict[str, str],
    timeout_seconds: int,
    state_dir: str | None = None,
) -> dict[str, Any] | None:
    cmd = [str(wrapper), "--format", "json", "workbench", "status"]
    if state_dir:
        cmd.extend(["--state-dir", state_dir])
    try:
        proc = subprocess.run(
            cmd,
            env=env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=max(1, min(timeout_seconds, 30)),
        )
    except (OSError, subprocess.SubprocessError):
        return None
    parsed = _parse_json_object(proc.stdout)
    if proc.returncode != 0 or not parsed or parsed.get("ok") is not True:
        return None
    return parsed


def _is_unpinned_bundled_transition(
    workbench: dict[str, Any],
    launch_record: dict[str, Any],
    *,
    running_app_dir: Path,
    release_root_resolved: Path,
) -> bool:
    return (
        workbench.get("status") == "bundled"
        and launch_record.get("appDirPinned") is not True
        and _path_is_within(running_app_dir, release_root_resolved.parent)
    )


def _workbench_restart_eligibility(
    status: dict[str, Any],
    workbench: dict[str, Any],
    *,
    upgraded_app_dir: Path,
    release_root_resolved: Path,
) -> tuple[str | None, str | None]:
    """Return ``(skip_reason, state_dir)`` for a running Workbench status payload."""
    running_app_raw = status.get("app_dir")
    if not isinstance(running_app_raw, str) or not running_app_raw.strip():
        return "status_unavailable", None
    try:
        running_app_dir = Path(running_app_raw).resolve()
    except OSError:
        return "status_unavailable", None

    state_dir = status.get("state_dir") if isinstance(status.get("state_dir"), str) else None
    launch_record = _read_workbench_launch_record(state_dir)
    same_app_dir = running_app_dir == upgraded_app_dir
    unpinned_bundled_transition = _is_unpinned_bundled_transition(
        workbench,
        launch_record,
        running_app_dir=running_app_dir,
        release_root_resolved=release_root_resolved,
    )
    if not (same_app_dir or unpinned_bundled_transition):
        return "skipped_different_app_dir", state_dir

    saved_source_raw = launch_record.get("sourceRoot")
    stale_source_root = False
    if isinstance(saved_source_raw, str) and saved_source_raw.strip():
        try:
            stale_source_root = Path(saved_source_raw).resolve() != release_root_resolved
        except OSError:
            stale_source_root = True

    needs_restart = (
        workbench.get("changes_applied") is True
        or stale_source_root
        or not same_app_dir
    )
    if not needs_restart:
        return "not_needed", state_dir
    return None, state_dir


def _managed_core_still_running(status: dict[str, Any] | None) -> bool:
    core = status.get("core") if isinstance(status, dict) else None
    # `workbench.ts` sets `core.managed` only after verifying both core.json and
    # live process ownership; `core.reachable` is diagnostic health only and can
    # time out while an owned Core process is still alive.
    return isinstance(core, dict) and core.get("managed") is True


def _workbench_stop_timed_out_result(
    workbench: dict[str, Any],
    *,
    reason: str,
    daemon_restart: str = "stop_timed_out",
    restart_error: str | None = None,
) -> dict[str, Any]:
    result: dict[str, Any] = {
        **workbench,
        "ok": False,
        "status": "stop_timed_out",
        "daemon_restart": daemon_restart,
        "restart_required": True,
        "reason": reason,
    }
    if restart_error:
        result["restart_error"] = restart_error
    return result


def _reconcile_replacement_workbench(
    workbench: dict[str, Any],
    *,
    recheck: dict[str, Any],
    upgraded_app_dir: Path,
    release_root_resolved: Path,
    core_still_running: bool = False,
    failure_status: str = "refresh_required",
    failure_reason: str,
    restart_error: str | None = None,
) -> dict[str, Any]:
    """Classify a different running Workbench instance observed after rebind without stopping it."""
    replacement_skip, _ = _workbench_restart_eligibility(
        recheck,
        workbench,
        upgraded_app_dir=upgraded_app_dir,
        release_root_resolved=release_root_resolved,
    )
    if replacement_skip in {"skipped_different_app_dir", "not_needed"} and not core_still_running:
        return {**workbench, "daemon_restart": replacement_skip}
    if failure_status == "stop_timed_out":
        return _workbench_stop_timed_out_result(
            workbench,
            reason=failure_reason,
            daemon_restart="instance_changed",
            restart_error=restart_error,
        )
    result: dict[str, Any] = {
        **workbench,
        "ok": False,
        "status": "refresh_required",
        "daemon_restart": "instance_changed",
        "restart_required": True,
        "reason": failure_reason,
    }
    if restart_error:
        result["restart_error"] = restart_error
    return result


def _reconcile_workbench_stop_timeout(
    workbench: dict[str, Any],
    *,
    recheck: dict[str, Any] | None,
    instance_id: str,
    upgraded_app_dir: Path,
    release_root_resolved: Path,
    reason: str,
    restart_error: str | None = None,
) -> dict[str, Any] | None:
    """Reconcile Workbench state after stop timed out or returned ``stopping``.

    Returns ``None`` only when readback proves shutdown finished cleanly (and any
    managed Core process has exited) so the caller may safely start the
    upgraded daemon. Otherwise returns a terminal result without re-issuing stop.
    """
    core_still_running = _managed_core_still_running(recheck)
    if (
        isinstance(recheck, dict)
        and recheck.get("state") == "stopped"
        and not core_still_running
    ):
        return None
    recheck_instance = (
        recheck.get("instance_id").strip()
        if isinstance(recheck, dict) and isinstance(recheck.get("instance_id"), str)
        else ""
    )
    if (
        isinstance(recheck, dict)
        and recheck.get("service") == "loopx-workbench"
        and recheck.get("state") == "running"
        and recheck_instance
        and recheck_instance != instance_id
    ):
        return _reconcile_replacement_workbench(
            workbench,
            recheck=recheck,
            upgraded_app_dir=upgraded_app_dir,
            release_root_resolved=release_root_resolved,
            core_still_running=core_still_running,
            failure_status="stop_timed_out",
            failure_reason="Workbench stop timed out and a different Workbench instance is now running",
            restart_error=restart_error,
        )
    return _workbench_stop_timed_out_result(
        workbench,
        reason=reason,
        restart_error=restart_error,
    )


def _verify_workbench_restart_adoption(
    start_payload: dict[str, Any],
    workbench: dict[str, Any],
    *,
    state_dir: str | None,
    upgraded_app_dir: Path,
    release_root_resolved: Path,
) -> dict[str, Any]:
    """Verify the running daemon after `workbench start` adopted the upgraded build."""
    post_state_dir = (
        start_payload.get("state_dir")
        if isinstance(start_payload.get("state_dir"), str) and start_payload.get("state_dir").strip()
        else state_dir
    )
    launch_record = _read_workbench_launch_record(post_state_dir)
    app_raw = start_payload.get("app_dir")
    if not isinstance(app_raw, str) or not app_raw.strip():
        app_raw = launch_record.get("appDir")
    if not isinstance(app_raw, str) or not app_raw.strip():
        return {
            **workbench,
            "ok": False,
            "status": "refresh_required",
            "daemon_restart": "refresh_required",
            "restart_required": True,
            "reason": "Workbench start did not report a verifiable app_dir",
        }
    try:
        running_app_dir = Path(app_raw).resolve()
    except OSError:
        return {
            **workbench,
            "ok": False,
            "status": "refresh_required",
            "daemon_restart": "refresh_required",
            "restart_required": True,
            "reason": "Workbench app_dir could not be resolved after start",
        }
    if running_app_dir != upgraded_app_dir:
        if _is_unpinned_bundled_transition(
            workbench,
            launch_record,
            running_app_dir=running_app_dir,
            release_root_resolved=release_root_resolved,
        ):
            return {
                **workbench,
                "ok": False,
                "status": "refresh_required",
                "daemon_restart": "stale_runtime_reused",
                "restart_required": True,
                "reason": "Workbench start reused an existing unpinned daemon running an older bundled release",
            }
        # Another launcher started an independent or pinned checkout in the
        # stop->start window; follow skip semantics without stopping it.
        return {**workbench, "daemon_restart": "skipped_different_app_dir"}

    saved_source_raw = launch_record.get("sourceRoot")
    if not isinstance(saved_source_raw, str) or not saved_source_raw.strip():
        return {
            **workbench,
            "ok": False,
            "status": "refresh_required",
            "daemon_restart": "refresh_required",
            "restart_required": True,
            "reason": "Workbench launch.json did not record the upgraded sourceRoot after start",
        }
    try:
        adopted_source_root = Path(saved_source_raw).resolve()
    except OSError:
        return {
            **workbench,
            "ok": False,
            "status": "refresh_required",
            "daemon_restart": "refresh_required",
            "restart_required": True,
            "reason": "Workbench sourceRoot could not be resolved after start",
        }
    if adopted_source_root != release_root_resolved:
        return {
            **workbench,
            "ok": False,
            "status": "refresh_required",
            "daemon_restart": "stale_runtime_reused",
            "restart_required": True,
            "reason": "Workbench start reused an existing daemon running an older runtime release",
        }
    # Never persist access_url or raw CLI output in upgrade receipts.
    return {**workbench, "daemon_restart": "restarted", "changes_applied": True}


def _refresh_running_workbench(
    payload: dict[str, Any],
    workbench: dict[str, Any],
    *,
    timeout_seconds: int,
    progress: Callable[[str], None] = lambda _stage: None,
) -> dict[str, Any]:
    """Restart an idle running Workbench daemon whose build or CLI release changed.

    Desktop App startup calls `loopx workbench start`, which reuses any running
    daemon at the same `app_dir` path. Stopping and restarting an idle daemon
    through the newly installed CLI wrapper ensures both compiled Workbench
    assets and `launch.json` `sourceRoot` match the upgraded release without
    ever forcing active turns (`--force` is never passed) or touching separate
    developer checkouts.
    """
    if workbench.get("ok") is not True:
        return workbench
    upgraded_dir_raw = workbench.get("workbench_dir")
    if not isinstance(upgraded_dir_raw, str) or not upgraded_dir_raw.strip():
        return workbench
    wrapper = _installed_cli_wrapper(payload)
    release_root = _installed_release_root(payload)
    if wrapper is None or release_root is None:
        return workbench

    child_env = _sanitized_child_env()
    status = _query_workbench_status(wrapper, env=child_env, timeout_seconds=timeout_seconds)
    if status is None:
        return {**workbench, "daemon_restart": "status_unavailable"}
    state = status.get("state")
    managed_core_running = state == "stopped" and _managed_core_still_running(status)
    if (
        not managed_core_running
        and (
            status.get("service") != "loopx-workbench"
            or state not in {"running", "stopping"}
        )
    ):
        return {**workbench, "daemon_restart": "not_running"}

    try:
        upgraded_app_dir = Path(upgraded_dir_raw).resolve()
        release_root_resolved = release_root.resolve()
    except OSError:
        return {**workbench, "daemon_restart": "status_unavailable"}

    if managed_core_running:
        state_dir = (
            status.get("state_dir")
            if isinstance(status.get("state_dir"), str)
            else None
        )
        launch_record = _read_workbench_launch_record(state_dir)
        saved_app_raw = launch_record.get("appDir")
        if isinstance(saved_app_raw, str) and saved_app_raw.strip():
            try:
                saved_app_dir = Path(saved_app_raw).resolve()
            except OSError:
                saved_app_dir = None
            if saved_app_dir is not None:
                same_app_dir = saved_app_dir == upgraded_app_dir
                unpinned_bundled = _is_unpinned_bundled_transition(
                    workbench,
                    launch_record,
                    running_app_dir=saved_app_dir,
                    release_root_resolved=release_root_resolved,
                )
                if not (same_app_dir or unpinned_bundled):
                    return {**workbench, "daemon_restart": "skipped_different_app_dir"}
        return _workbench_stop_timed_out_result(
            workbench,
            reason="Workbench stopped, but its managed Core is still shutting down",
        )

    if state == "stopping":
        skip_reason, _ = _workbench_restart_eligibility(
            status,
            workbench,
            upgraded_app_dir=upgraded_app_dir,
            release_root_resolved=release_root_resolved,
        )
        if skip_reason == "skipped_different_app_dir":
            return {**workbench, "daemon_restart": skip_reason}
        return _workbench_stop_timed_out_result(
            workbench,
            reason="Workbench accepted stop and is still shutting down",
        )

    instance_id_raw = status.get("instance_id")
    if not isinstance(instance_id_raw, str) or not instance_id_raw.strip():
        return {**workbench, "daemon_restart": "status_unavailable"}
    instance_id = instance_id_raw.strip()

    skip_reason, state_dir = _workbench_restart_eligibility(
        status,
        workbench,
        upgraded_app_dir=upgraded_app_dir,
        release_root_resolved=release_root_resolved,
    )
    if skip_reason is not None:
        return {**workbench, "daemon_restart": skip_reason}

    running_threads = status.get("running_threads")
    if type(running_threads) is int and running_threads > 0:
        return {**workbench, "daemon_restart": "deferred_busy", "restart_required": True}

    progress("Restarting idle LoopX Workbench daemon for updated build")
    state_args = ["--state-dir", state_dir] if state_dir else []
    try:
        stop_proc = subprocess.run(
            [
                str(wrapper),
                "--format",
                "json",
                "workbench",
                "stop",
                *state_args,
                "--expected-instance-id",
                instance_id,
            ],
            env=child_env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=max(1, min(timeout_seconds, 30)),
        )
    except subprocess.TimeoutExpired as error:
        recheck = _query_workbench_status(
            wrapper, env=child_env, timeout_seconds=timeout_seconds, state_dir=state_dir
        )
        reconciled = _reconcile_workbench_stop_timeout(
            workbench,
            recheck=recheck,
            instance_id=instance_id,
            upgraded_app_dir=upgraded_app_dir,
            release_root_resolved=release_root_resolved,
            reason="Workbench stop command timed out before confirming shutdown",
            restart_error=type(error).__name__,
        )
        if reconciled is not None:
            return reconciled
    except (OSError, subprocess.SubprocessError) as error:
        return {
            **workbench,
            "daemon_restart": "stop_failed",
            "restart_required": True,
            "restart_error": type(error).__name__,
        }
    else:
        stop_payload = _parse_json_object(stop_proc.stdout) or {}
        if (
            stop_proc.returncode != 0
            or stop_payload.get("ok") is not True
            or stop_payload.get("state") != "stopped"
        ):
            recheck = _query_workbench_status(
                wrapper, env=child_env, timeout_seconds=timeout_seconds, state_dir=state_dir
            )
            if stop_payload.get("state") == "stopping" or (
                isinstance(recheck, dict) and recheck.get("state") == "stopping"
            ):
                # Stop was already accepted and the daemon (or managed Core) did not
                # finish draining within the wait window. Only proceed to start if
                # readback confirms shutdown finished cleanly; never misclassify as
                # deferred_busy or report upgrade_complete=true while still draining.
                reconciled = _reconcile_workbench_stop_timeout(
                    workbench,
                    recheck=recheck,
                    instance_id=instance_id,
                    upgraded_app_dir=upgraded_app_dir,
                    release_root_resolved=release_root_resolved,
                    reason=str(
                        stop_payload.get("error")
                        or "Workbench shutdown did not finish within the wait window"
                    ),
                )
                if reconciled is not None:
                    return reconciled
            else:
                recheck_instance = (
                    recheck.get("instance_id").strip()
                    if isinstance(recheck, dict) and isinstance(recheck.get("instance_id"), str)
                    else ""
                )
                instance_changed = (
                    stop_payload.get("error_code") == "instance_mismatch"
                    or (
                        recheck is not None
                        and (
                            recheck.get("state") != "running"
                            or recheck_instance != instance_id
                        )
                    )
                )
                if instance_changed:
                    if recheck is None:
                        return {
                            **workbench,
                            "ok": False,
                            "status": "refresh_required",
                            "daemon_restart": "status_unavailable",
                            "restart_required": True,
                            "reason": "Workbench instance changed before stop completed and replacement status could not be verified",
                        }
                    if recheck.get("service") != "loopx-workbench" or recheck.get("state") != "running":
                        if recheck.get("state") == "stopped" and _managed_core_still_running(recheck):
                            return _workbench_stop_timed_out_result(
                                workbench,
                                reason="Workbench stopped, but its managed Core is still shutting down",
                            )
                        return {**workbench, "daemon_restart": "not_running"}
                    return _reconcile_replacement_workbench(
                        workbench,
                        recheck=recheck,
                        upgraded_app_dir=upgraded_app_dir,
                        release_root_resolved=release_root_resolved,
                        failure_status="refresh_required",
                        failure_reason=(
                            "Workbench instance changed before stop completed and the replacement "
                            "daemon still requires a refresh to adopt the upgraded release"
                        ),
                    )
                recheck_threads = recheck.get("running_threads") if recheck else None
                if (
                    recheck is not None
                    and recheck.get("state") == "running"
                    and recheck_instance == instance_id
                    and type(recheck_threads) is int
                    and recheck_threads > 0
                ):
                    return {**workbench, "daemon_restart": "deferred_busy", "restart_required": True}
                return {**workbench, "daemon_restart": "stop_failed", "restart_required": True}

    start_cmd = [str(wrapper), "--format", "json", "workbench", "start", *state_args]
    core = status.get("core")
    if isinstance(core, dict) and core.get("managed") is True:
        start_cmd.append("--with-core")
        core_port = _managed_core_port(status)
        if core_port is not None:
            start_cmd.extend(["--core-port", str(core_port)])
    try:
        start_proc = subprocess.run(
            start_cmd,
            env=child_env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=max(1, min(timeout_seconds, 60)),
        )
    except (OSError, subprocess.SubprocessError) as error:
        return {
            **workbench,
            "ok": False,
            "status": "restart_failed",
            "daemon_restart": "restart_failed",
            "restart_required": True,
            "reason": type(error).__name__,
        }
    start_payload = _parse_json_object(start_proc.stdout) or {}
    if (
        start_proc.returncode == 0
        and start_payload.get("ok") is True
        and start_payload.get("state") == "running"
    ):
        return _verify_workbench_restart_adoption(
            start_payload,
            workbench,
            state_dir=state_dir,
            upgraded_app_dir=upgraded_app_dir,
            release_root_resolved=release_root_resolved,
        )
    return {
        **workbench,
        "ok": False,
        "status": "restart_failed",
        "daemon_restart": "restart_failed",
        "restart_required": True,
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
    if workbench.get("ok") is True:
        workbench = _refresh_running_workbench(
            payload, workbench, timeout_seconds=timeout_seconds, progress=progress
        )
    payload["workbench_upgrade"] = workbench
    try:
        progress(
            "Preparing App update before restart; then verifying native service readiness"
        )
        desktop = _upgrade_desktop(desktop, timeout_seconds, progress)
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
        elif workbench.get("status") == "restart_failed":
            action = (
                "Workbench stopped for upgrade but did not restart cleanly. "
                "Run `loopx workbench start` or inspect daemon.log."
            )
        elif workbench.get("status") == "stop_timed_out":
            action = (
                "Workbench accepted stop for upgrade but is still shutting down. "
                "Wait for shutdown to finish, check `loopx workbench status`, then run `loopx workbench start`."
            )
        elif workbench.get("status") == "refresh_required":
            if workbench.get("daemon_restart") == "instance_changed":
                action = (
                    "A different Workbench daemon started before stop completed and is still running an older runtime release. "
                    "When idle, run `loopx workbench stop && loopx workbench start` to adopt the upgraded release."
                )
            else:
                action = (
                    "Workbench start reused an existing daemon running an older runtime release. "
                    "When idle, run `loopx workbench stop && loopx workbench start` to adopt the upgraded release."
                )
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
        wb_line = f"- Workbench: {workbench.get('status', 'not checked')}"
        daemon_restart = workbench.get("daemon_restart")
        if daemon_restart == "restarted":
            wb_line += " (daemon restarted)"
        elif daemon_restart == "deferred_busy":
            wb_line += (
                " (daemon restart deferred: active threads running; "
                "run `loopx workbench stop && loopx workbench start` when idle)"
            )
        elif daemon_restart == "stop_failed":
            wb_line += (
                " (daemon restart required: run `loopx workbench stop && loopx workbench start`)"
            )
        elif daemon_restart in {"stale_runtime_reused", "refresh_required", "instance_changed"}:
            wb_line += (
                " (daemon still on older runtime; run `loopx workbench stop && loopx workbench start` when idle)"
            )
        lines.append(wb_line)
    if not payload.get("ok"):
        lines.append(
            f"- Next: {payload.get('recommended_action') or payload.get('error')}"
        )
        if readback.get("details", {}).get("code"):
            lines.append(f"- App error: {readback['details']['code']}")
    return "\n".join(lines) + "\n"
