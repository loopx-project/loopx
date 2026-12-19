"""CLI transport for the LoopX Workbench TypeScript lifecycle owner."""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from pathlib import Path

from ..command_invocation import pin_cli_path
from ..control_plane.runtime.node_probe import NODE_BIN_ENV_VAR, node_typescript_flags, probe_node
from ..paths import global_registry_path


def workbench_cli_is_available(*, standalone_core: bool | None = None) -> bool:
    """Return True when the active installation exposes the `loopx workbench` CLI."""
    if standalone_core is None:
        from ..cli_runtime import _standalone_core

        standalone_core = _standalone_core()
    if not standalone_core:
        return True
    from ..python_install_owner import split_cli_compatibility_ready

    return split_cli_compatibility_ready()


def _workdir_path(value: str) -> str:
    if not value.strip():
        raise argparse.ArgumentTypeError("--workdir requires a project directory")
    return str(Path(value).expanduser().resolve())


def register_workbench_command(subparsers, add_format) -> None:
    parser = subparsers.add_parser("workbench", help="Start, inspect or stop the LoopX Workbench.")
    actions = parser.add_subparsers(dest="workbench_action", required=True)
    for action in ("start", "status", "stop"):
        child = actions.add_parser(action)
        child.add_argument("--state-dir", help="Reuse a Workbench state directory (or WORKBENCH_STATE_DIR).")
        if action == "start":
            child.add_argument("--autostart", action="store_true", help="Enable current-user login startup and failure recovery (macOS/Linux).")
            child.add_argument("--workbench-dir", help="Built apps/workbench directory (or LOOPX_WORKBENCH_DIR).")
            child.add_argument("--workdir", action="append", type=_workdir_path, help="Allow this project directory. Repeat for multiple roots. Saved across restarts.")
            child.add_argument("--registry", dest="workbench_registry", help="Use this local Goal registry across restarts.")
            child.add_argument("--env-file", help="Existing Workbench .env; defaults to STATE/.env.")
            child.add_argument("--port", type=int, help="HTTP port on first start (default: WORKBENCH_PORT or 8796).")
            child.add_argument("--with-core", action="store_true", help="Ensure a loopback LoopX Core is running (managed under this state dir if started here).")
            child.add_argument("--core-port", type=int, help="LoopX Core HTTP port when --with-core is used (default: 8767).")
        if action == "stop":
            child.add_argument("--disable-autostart", action="store_true", help="Stop and remove this instance's login-start registration; keep its data.")
            child.add_argument("--force", action="store_true", help="Also interrupt running agent turns.")
        add_format(child)


def render_workbench(payload: dict) -> str:
    lines = [f"LoopX Workbench: {payload.get('state', 'unavailable')}"]
    for field in ("url", "access_url", "state_dir", "data_dir", "log", "error", "next_action"):
        if payload.get(field):
            lines.append(f"{field}: {payload[field]}")
    core = payload.get("core")
    if core:
        ownership = " (managed)" if core.get("managed") else ""
        lines.append(f"Core: {'reachable' if core['reachable'] else 'unavailable (Goal features need Core)'}{ownership} — {core['url']}")
    if auto := payload.get("autostart"):
        state = "unknown" if auto.get("enabled") is None else "enabled" if auto["enabled"] else "disabled"
        lines.append(f"Login autostart: {state}" + (f" ({auto['manager']})" if auto.get("manager") else ""))
        if auto.get("error"):
            lines.append(f"Autostart: {auto['error']}")
    if payload.get("access_url"):
        lines.append("The login link is private; do not share it in public logs.")
    return "\n".join(lines)


def handle_workbench_command(args, *, print_payload, output_format, explicit_registry=None) -> int:
    probe = probe_node()
    if not probe.ready or not probe.executable:
        payload = {"ok": False, "error": probe.failure_message, "next_action": probe.recommended_action}
    else:
        root = Path(__file__).resolve().parents[2]
        selected = getattr(args, "workbench_registry", None) or explicit_registry
        raw_runtime_root = getattr(args, "runtime_root", None)
        runtime_root = (
            pin_cli_path(raw_runtime_root)
            if isinstance(raw_runtime_root, str) and raw_runtime_root.strip()
            else None
        )
        global_registry = None
        if args.workbench_action == "start":
            if runtime_root or str(selected) == "@host-global":
                global_registry = global_registry_path(Path(runtime_root) if runtime_root else None)
            elif not selected:
                try:
                    global_registry = global_registry_path(None)
                except ValueError:
                    # Dual default registries exist; let workbench.ts reuse any configured
                    # LOOCHAT_LOOPX_REGISTRY in STATE/.env instead of aborting on discovery.
                    global_registry = None
        registry = global_registry if str(selected) == "@host-global" else selected
        request = {
            "action": args.workbench_action,
            "stateDir": args.state_dir,
            "defaultRegistry": str(global_registry) if global_registry else None,
            "discoveryCwd": str(Path.cwd()) if args.workbench_action == "start" else None,
            "registry": str(Path(registry).expanduser().resolve()) if registry else None,
            "runtimeRoot": runtime_root,
            "workdirs": getattr(args, "workdir", None) or [],
            "appDir": getattr(args, "workbench_dir", None),
            "envFile": getattr(args, "env_file", None),
            "port": getattr(args, "port", None),
            "withCore": getattr(args, "with_core", False),
            "corePort": getattr(args, "core_port", None),
            "pythonExecutable": sys.executable,
            "force": getattr(args, "force", False),
            "autostart": getattr(args, "autostart", False),
            "disableAutostart": getattr(args, "disable_autostart", False),
            "sourceRoot": str(root),
        }
        entry = root / "loopx/control_plane/runtime/workbench.ts"
        try:
            result = subprocess.run(
                [
                    probe.executable,
                    "--no-warnings",
                    "--experimental-strip-types",
                    *node_typescript_flags(),
                    str(entry),
                ],
                input=json.dumps(request), capture_output=True, text=True, encoding="utf-8",
                # Core changes cwd and Workbench accounts can replace PATH.
                env={**os.environ, NODE_BIN_ENV_VAR: probe.executable}, timeout=65, check=False,
            )
            payload = json.loads(result.stdout)
        except (OSError, subprocess.TimeoutExpired, json.JSONDecodeError) as exc:
            payload = {"ok": False, "error": f"Workbench lifecycle could not answer: {type(exc).__name__}"}
    print_payload(payload, output_format(args), render_workbench)
    return 0 if payload.get("ok") else 1
