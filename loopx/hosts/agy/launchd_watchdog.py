"""macOS LaunchAgent plist builder and installer for the Antigravity watchdog."""

from __future__ import annotations

import argparse
from collections.abc import Mapping
import hashlib
import os
from pathlib import Path
import plistlib
import re
import shutil
import subprocess
import sys

from loopx.control_plane.runtime.node_probe import (
    NODE_BIN_ENV_VAR,
    resolve_node_executable,
)
from . import (
    build_antigravity_host_runtime_args,
    resolve_antigravity_runtime_bins,
)

DEFAULT_LAUNCHD_INTERVAL_SECONDS = 300
MIN_LAUNCHD_INTERVAL_SECONDS = 60
DEFAULT_LONG_IDLE_SECONDS = 2400
MIN_STALL_COOLDOWN_SECONDS = 1800
_LABEL_PATTERN = re.compile(r"^[A-Za-z0-9._-]+$")
_DEFAULT_LAUNCHD_PATH = "/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin"
_HOST_GLOBAL_REGISTRY_SELECTOR = "@host-global"


def _resolved_optional_path(
    raw: str | None, *, preserve_tokens: frozenset[str] = frozenset()
) -> str | None:
    if not isinstance(raw, str):
        return None
    stripped = raw.strip()
    if not stripped:
        return None
    if stripped in preserve_tokens:
        return stripped
    return str(Path(stripped).expanduser().resolve())


def _resolved_launchd_path(
    env_path: str | None = None,
    *,
    python_bin: str | None = None,
    cli_bin: str | None = None,
    resolve_local_executable: bool = True,
) -> str:
    raw = env_path
    if raw is None and resolve_local_executable:
        raw = os.environ.get("PATH")
    parts = [entry for entry in (raw or "").split(os.pathsep) if entry.strip()]
    if not parts:
        parts = _DEFAULT_LAUNCHD_PATH.split(os.pathsep)
    if resolve_local_executable:
        configured_node = os.environ.get(NODE_BIN_ENV_VAR)
        has_explicit_node = configured_node is not None and bool(configured_node.strip(" \t"))
        search_path = os.pathsep.join(parts)
        node_bin = (
            None
            if has_explicit_node
            else (shutil.which("node", path=search_path) or shutil.which("node"))
        )
        extras: list[str] = []
        if node_bin:
            extras.append(str(Path(os.path.abspath(node_bin)).parent))
        for candidate in (python_bin, cli_bin):
            if candidate and Path(candidate).is_absolute():
                extras.append(str(Path(candidate).parent))
        extras.extend(["/usr/bin", "/bin"])
        for entry in extras:
            if entry not in parts:
                parts.append(entry)
    deduped: list[str] = []
    for entry in parts:
        if entry not in deduped:
            deduped.append(entry)
    return os.pathsep.join(deduped)


def default_launchd_label(goal_id: str, agent_id: str, conversation_id: str) -> str:
    """Return a deterministic, path-safe LaunchAgent label for one bound session."""
    digest = hashlib.sha256(
        f"{goal_id}:{agent_id}:{conversation_id}".encode("utf-8")
    ).hexdigest()[:12]
    return f"com.loopx.agy-watchdog.{digest}"


def validated_launchd_label(
    label: str | None, *, goal_id: str, agent_id: str, conversation_id: str
) -> str:
    """Validate an explicit LaunchAgent label or derive the deterministic default."""
    resolved = (
        label.strip()
        if isinstance(label, str) and label.strip()
        else default_launchd_label(goal_id, agent_id, conversation_id)
    )
    if ".." in resolved or not _LABEL_PATTERN.fullmatch(resolved):
        raise ValueError("launchd label contains unsafe path characters")
    return resolved


def build_antigravity_launchd_plist(
    *,
    goal_id: str,
    agent_id: str,
    conversation_id: str,
    cli_bin: str = "loopx",
    registry: str | None = None,
    runtime_root: str | None = None,
    state_dir: str | None = None,
    log_dir: str | None = None,
    label: str | None = None,
    interval_seconds: int = DEFAULT_LAUNCHD_INTERVAL_SECONDS,
    long_idle_seconds: int = DEFAULT_LONG_IDLE_SECONDS,
    cooldown_seconds: int = MIN_STALL_COOLDOWN_SECONDS,
    resolve_local_executable: bool = True,
    env_path: str | None = None,
) -> dict[str, object]:
    """Build a reboot-surviving macOS LaunchAgent plist for `heartbeat-tick`."""
    resolved_label = validated_launchd_label(
        label, goal_id=goal_id, agent_id=agent_id, conversation_id=conversation_id
    )
    python_bin, resolved_cli_bin = resolve_antigravity_runtime_bins(
        cli_bin, resolve_local_executable=resolve_local_executable
    )
    resolved_state = _resolved_optional_path(state_dir) or str(
        (Path.home() / ".loopx/host-state/antigravity").resolve()
    )
    resolved_logs = Path(
        _resolved_optional_path(log_dir) or str(Path(resolved_state) / "logs")
    )
    resolved_registry = _resolved_optional_path(
        registry, preserve_tokens=frozenset({_HOST_GLOBAL_REGISTRY_SELECTOR})
    )
    resolved_runtime_root = _resolved_optional_path(runtime_root)
    program_args = build_antigravity_host_runtime_args(
        "heartbeat-tick",
        cli_bin=resolved_cli_bin,
        goal_id=goal_id,
        agent_id=agent_id,
        conversation_id=conversation_id,
        runtime_root=resolved_runtime_root,
        registry=resolved_registry,
        resolve_local_executable=resolve_local_executable,
        extra_args=[
            "--state-dir",
            resolved_state,
            "--long-idle-seconds",
            str(max(60, int(long_idle_seconds))),
            "--cooldown-seconds",
            str(max(MIN_STALL_COOLDOWN_SECONDS, int(cooldown_seconds))),
        ],
        resolved_bins=(python_bin, resolved_cli_bin),
    )
    env_vars: dict[str, str] = {
        "LOOPX_USAGE_PING": "0",
        "PATH": _resolved_launchd_path(
            env_path,
            python_bin=python_bin,
            cli_bin=resolved_cli_bin,
            resolve_local_executable=resolve_local_executable,
        ),
    }
    if resolve_local_executable:
        configured_node = os.environ.get(NODE_BIN_ENV_VAR)
        if configured_node is not None and configured_node.strip(" \t"):
            resolved_node = resolve_node_executable()
            if resolved_node is None:
                raise ValueError(f"{NODE_BIN_ENV_VAR} does not select an executable")
            env_vars[NODE_BIN_ENV_VAR] = resolved_node
    return {
        "Label": resolved_label,
        "ProgramArguments": program_args,
        "RunAtLoad": True,
        "StartInterval": max(MIN_LAUNCHD_INTERVAL_SECONDS, int(interval_seconds)),
        "ProcessType": "Background",
        "StandardOutPath": str(resolved_logs / f"{resolved_label}.stdout.log"),
        "StandardErrorPath": str(resolved_logs / f"{resolved_label}.stderr.log"),
        "EnvironmentVariables": env_vars,
    }


def _run_launchctl(
    argv: list[str],
    *,
    timeout: float = 5.0,
    env: Mapping[str, str] | None = None,
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["launchctl", *argv],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=timeout,
        env=dict(env) if env is not None else None,
    )


def probe_launchd_agent_load_state(
    label: str,
    *,
    timeout_seconds: float = 2.0,
    platform: str | None = None,
    env: Mapping[str, str] | None = None,
) -> tuple[str, str | None]:
    """Probe bounded ``launchctl print gui/<uid>/<label>`` load state on macOS.

    Returns ``(load_state, error_kind)`` where ``load_state`` is one of:
    - ``"loaded"``: ``launchd`` confirmed the service is loaded (exit code 0).
    - ``"unloaded"``: ``launchd`` confirmed the service is absent (exit code 113 / ``could not find service``).
    - ``"readback_unknown"``: ``launchctl`` timed out, is unavailable, or returned an inconclusive status.
    """
    effective_platform = sys.platform if platform is None else platform
    if effective_platform != "darwin":
        return "readback_unknown", "launchd_unsupported_platform"
    uid = os.getuid() if hasattr(os, "getuid") else None
    if not isinstance(uid, int):
        return "readback_unknown", "launchd_uid_unavailable"
    target = f"gui/{uid}/{label}"
    try:
        readback = _run_launchctl(["print", target], timeout=timeout_seconds, env=env)
    except subprocess.TimeoutExpired:
        return "readback_unknown", "launchctl_timeout"
    except (OSError, subprocess.SubprocessError):
        return "readback_unknown", "launchctl_unavailable"
    if readback.returncode == 0:
        return "loaded", None
    readback_text = f"{readback.stdout}\n{readback.stderr}".lower()
    if readback.returncode == 113 or "could not find service" in readback_text:
        return "unloaded", "launchd_service_not_loaded"
    return "readback_unknown", "launchctl_readback_failed"


def _uninstall_launchd_agent(label: str) -> tuple[bool, bool | None, str | None]:
    """Boot out the LaunchAgent and verify via launchd readback that it is unloaded."""
    uid = os.getuid() if hasattr(os, "getuid") else None
    if not isinstance(uid, int):
        return False, None, "launchd_uid_unavailable"
    target = f"gui/{uid}/{label}"
    try:
        bootout = _run_launchctl(["bootout", target])
        readback = _run_launchctl(["print", target])
    except (OSError, subprocess.SubprocessError):
        return False, None, "launchctl_unavailable"
    if readback.returncode == 0:
        error_kind = (
            "launchctl_bootout_failed"
            if bootout.returncode != 0
            else "launchctl_still_loaded"
        )
        return False, True, error_kind
    readback_text = f"{readback.stdout}\n{readback.stderr}".lower()
    bootout_text = f"{bootout.stdout}\n{bootout.stderr}".lower()
    absent_confirmed = (
        readback.returncode == 113
        or "could not find service" in readback_text
    )
    if not absent_confirmed:
        bootout_absent_claim = (
            bootout.returncode == 0
            or "no such process" in bootout_text
            or "could not find service" in bootout_text
        )
        return (
            False,
            None,
            "launchctl_readback_failed"
            if bootout_absent_claim
            else "launchctl_bootout_failed",
        )
    return True, False, None


def _reload_launchd_agent(label: str, plist_path: Path) -> tuple[bool, str | None]:
    uid = os.getuid() if hasattr(os, "getuid") else None
    if not isinstance(uid, int):
        return False, "launchd_uid_unavailable"
    domain = f"gui/{uid}"
    _run_launchctl(["bootout", f"{domain}/{label}"])
    loaded = _run_launchctl(["bootstrap", domain, str(plist_path)])
    if loaded.returncode != 0:
        return False, "launchctl_bootstrap_failed"
    readback = _run_launchctl(["print", f"{domain}/{label}"])
    if readback.returncode != 0:
        return False, "launchctl_readback_failed"
    return True, None


def _write_plist_atomic(plist_path: Path, payload: dict[str, object]) -> None:
    plist_path.parent.mkdir(parents=True, exist_ok=True)
    Path(str(payload["StandardOutPath"])).parent.mkdir(parents=True, exist_ok=True)
    temporary = plist_path.with_suffix(".tmp")
    with temporary.open("wb") as stream:
        temporary.chmod(0o644)
        stream.write(plistlib.dumps(payload))
        stream.flush()
        os.fsync(stream.fileno())
    temporary.replace(plist_path)


def install_launchd(args: argparse.Namespace) -> dict[str, object]:
    """Preview, write, load, or uninstall the Antigravity reboot-survival LaunchAgent."""
    label = validated_launchd_label(
        getattr(args, "label", None),
        goal_id=str(args.goal_id),
        agent_id=str(args.agent_id),
        conversation_id=str(args.conversation_id),
    )
    agents_dir = Path(
        _resolved_optional_path(getattr(args, "launch_agents_dir", None))
        or str((Path.home() / "Library/LaunchAgents").resolve())
    )
    plist_path = agents_dir / f"{label}.plist"
    execute = bool(getattr(args, "execute", False))
    no_load = bool(getattr(args, "no_load", False))
    uninstall = bool(getattr(args, "uninstall", False))
    operation = "uninstall-launchd" if uninstall else "install-launchd"

    if uninstall:
        if not execute:
            return {
                "ok": True,
                "operation": operation,
                "dry_run": True,
                "uninstalled": False,
                "exists": plist_path.exists(),
                "label": label,
                "plist_path": str(plist_path),
            }
        if not no_load:
            if sys.platform != "darwin":
                return {
                    "ok": False,
                    "operation": operation,
                    "dry_run": False,
                    "uninstalled": False,
                    "error_kind": "launchd_unsupported_platform",
                    "label": label,
                    "plist_path": str(plist_path),
                }
            uninstalled, loaded_state, error_kind = _uninstall_launchd_agent(label)
            if not uninstalled:
                return {
                    "ok": False,
                    "operation": operation,
                    "dry_run": False,
                    "uninstalled": False,
                    "loaded": loaded_state,
                    "error_kind": error_kind,
                    "label": label,
                    "plist_path": str(plist_path),
                }
        plist_path.unlink(missing_ok=True)
        return {
            "ok": True,
            "operation": operation,
            "dry_run": False,
            "uninstalled": True,
            "loaded": False if not no_load else None,
            "label": label,
            "plist_path": str(plist_path),
        }

    raw_state_dir = getattr(args, "state_dir", None)
    plist_payload = build_antigravity_launchd_plist(
        goal_id=str(args.goal_id),
        agent_id=str(args.agent_id),
        conversation_id=str(args.conversation_id),
        cli_bin=str(args.cli_bin),
        registry=getattr(args, "registry", None),
        runtime_root=getattr(args, "runtime_root", None),
        state_dir=str(raw_state_dir) if raw_state_dir is not None else None,
        log_dir=getattr(args, "log_dir", None),
        label=label,
        interval_seconds=int(
            getattr(args, "interval_seconds", DEFAULT_LAUNCHD_INTERVAL_SECONDS)
        ),
        long_idle_seconds=int(
            getattr(args, "long_idle_seconds", DEFAULT_LONG_IDLE_SECONDS)
        ),
        cooldown_seconds=int(
            getattr(args, "cooldown_seconds", MIN_STALL_COOLDOWN_SECONDS)
        ),
    )
    if not execute:
        return {
            "ok": True,
            "operation": operation,
            "dry_run": True,
            "written": False,
            "loaded": False,
            "label": label,
            "plist_path": str(plist_path),
            "plist": plist_payload,
        }
    if not no_load and sys.platform != "darwin":
        return {
            "ok": False,
            "operation": operation,
            "dry_run": False,
            "written": False,
            "loaded": False,
            "error_kind": "launchd_unsupported_platform",
            "label": label,
            "plist_path": str(plist_path),
        }
    _write_plist_atomic(plist_path, plist_payload)
    loaded = False
    if not no_load:
        loaded, error_kind = _reload_launchd_agent(label, plist_path)
        if error_kind is not None:
            return {
                "ok": False,
                "operation": operation,
                "dry_run": False,
                "written": True,
                "loaded": False,
                "error_kind": error_kind,
                "label": label,
                "plist_path": str(plist_path),
            }
    return {
        "ok": True,
        "operation": operation,
        "dry_run": False,
        "written": True,
        "loaded": loaded,
        "label": label,
        "plist_path": str(plist_path),
    }
