"""Registration and dispatch for the update command.

Refs GH-C06. This group was carved out of `support_control.py`, which registers
several unrelated top-level commands in one module that sits just under the
1000-line default budget in
`examples/cli-command-module-size-ownership-command-modularization-smoke.py`.

`update` is one group: it inspects, plans, applies, or rolls back the active
LoopX installation, and it is the only support-control command that mutates the
install itself. Its parser flags and its dispatch branch therefore move
together, and the public invocation is unchanged.

The command stays inside `SUPPORT_CONTROL_COMMANDS` because the top-level
support-control router dispatches on that set.
"""

from __future__ import annotations

import argparse
import importlib
import json
import os
import sys
import zipimport
from collections.abc import Callable
from pathlib import Path
from functools import partial
from typing import Any

_LAZY_IMPORTS: dict[str, tuple[str, str]] = {
    "load_registry": ("..history", "load_registry"),
    "resolve_runtime_root": ("..paths", "resolve_runtime_root"),
    "SPLIT_UPDATE_GUIDANCE": ("..python_install_owner", "SPLIT_UPDATE_GUIDANCE"),
    "UpdateAction": ("..self_update", "UpdateAction"),
    "build_rollback_plan": ("..self_update", "build_rollback_plan"),
    "build_update_plan": ("..self_update", "build_update_plan"),
    "execute_rollback_plan": ("..self_update", "execute_rollback_plan"),
    "execute_update_plan": ("..self_update", "execute_update_plan"),
    "render_update_plan_markdown": ("..self_update", "render_update_plan_markdown"),
    "resolve_update_action": ("..self_update", "resolve_update_action"),
    "explicit_global_registry": (".support_control_registry", "explicit_global_registry"),
}


def _resolve(name: str) -> Any:
    module_globals = globals()
    if name in module_globals:
        return module_globals[name]
    spec = _LAZY_IMPORTS.get(name)
    if spec is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    module_name, attr_name = spec
    return getattr(importlib.import_module(module_name, __package__), attr_name)


def __getattr__(name: str) -> Any:
    return _resolve(name)


def __dir__() -> list[str]:
    return sorted(set(globals()) | set(_LAZY_IMPORTS))

_UPDATE_ACTION_CHOICES = ("check", "plan", "apply", "status", "activate")

PrintPayload = Callable[
    [dict[str, object], str, Callable[[dict[str, object]], str]],
    None,
]
FormatSelector = Callable[..., str]
AddFormat = Callable[[argparse.ArgumentParser], None]

UPDATE_CONTROL_COMMANDS = {"update", "upgrade"}


def _selected_runtime_route(
    registry_path: Path, runtime_root: str | None, *, registry_was_supplied: bool,
) -> tuple[Path, Path]:
    selected_registry = registry_path if registry_was_supplied else _resolve("explicit_global_registry")(
        runtime_root, registry_path=registry_path,
    )
    selected_runtime = _resolve("resolve_runtime_root")(
        _resolve("load_registry")(selected_registry) if selected_registry.exists() else {},
        runtime_root, registry_path=selected_registry,
    )
    return selected_registry, selected_runtime


def register_update_command(
    subparsers: argparse._SubParsersAction,
    add_subcommand_format: AddFormat,
    *,
    standalone_core: bool = False,
) -> None:
    update_parser = subparsers.add_parser(
        "update",
        aliases=["upgrade"],
        help="Inspect or apply an update using the active installation owner.",
        description=(
            "Use `update check` or `update plan` to inspect the installed split runtime "
            "and its update path."
            if standalone_core else
            "Use `update check` for a read-only freshness probe, `update plan` for the "
            "full no-write plan, or `update apply` for an explicit archive-snapshot "
            "mutation. Bare `update` remains a read-only plan. `upgrade` applies "
            "the update and updates/restarts an installed macOS App in one command."
        ),
    )
    add_subcommand_format(update_parser)
    update_parser.add_argument(
        "update_action",
        nargs="?",
        choices=_UPDATE_ACTION_CHOICES,
        help="Explicit intent: check (read only), plan (read only), or apply (mutating).",
    )
    update_mode = update_parser.add_mutually_exclusive_group()
    update_mode.add_argument(
        "--check",
        action="store_true",
        help="Compatibility alias for `loopx update check`.",
    )
    update_mode.add_argument(
        "--dry-run",
        action="store_true",
        help="Compatibility alias for `loopx update plan`.",
    )
    update_mode.add_argument(
        "--execute",
        action="store_true",
        help="Compatibility alias for `loopx update apply`; prefer the explicit action.",
    )
    update_mode.add_argument(
        "--rollback",
        metavar="RELEASE_ID",
        help="Repoint the user-local loopx command to a release id, or use `previous` for the prior snapshot.",
    )
    update_parser.add_argument(
        "--repo",
        help="GitHub repo owner/name used by the installer archive. Defaults to LOOPX_REPO or loopx-project/loopx.",
    )
    update_parser.add_argument(
        "--ref",
        help="Update channel/tag/SHA. Inherits the installed snapshot's choice; new installs use stable.",
    )
    update_parser.add_argument("--source", action="store_true", help="Explicitly download and build a source snapshot instead of a prebuilt runtime.")
    update_parser.add_argument("--allow-downgrade", action="store_true", help="Explicitly accept an older, diverged or unverified snapshot target.")
    update_parser.add_argument("--background", action="store_true", help="Start or observe one durable update and return its operation id immediately.")
    update_parser.add_argument("--operation-id", help="Read a previous update with `update status --operation-id ID`.")
    update_parser.add_argument("--service", choices=("all", "chat"),
        help="With update activate, retry installed managed services (default: all).")
    update_parser.add_argument("--port", type=int,
        help="With update activate --service chat, select its loopback port (default: 8767).")
    update_parser.add_argument("--runtime-executable",
        help="With update activate (--service all or --service chat), align managed services with this qualified runtime while retaining their data and account routes.")
    update_parser.add_argument(
        "--archive-url",
        help="Explicit tarball URL passed to the installer as LOOPX_ARCHIVE_URL.",
    )
    update_parser.add_argument(
        "--installed-doctor-json",
        help=(
            "Local JSON output from the installed `loopx --format json doctor`; "
            "valid only with --check for source-versus-installed qualification."
        ),
    )
    update_parser.add_argument(
        "--timeout-seconds",
        type=int,
        default=600,
        help="Timeout for `update apply` installer and post-update doctor commands.",
    )


def handle_update_command(
    args: argparse.Namespace,
    *,
    registry_path: Path,
    registry_was_supplied: bool,
    print_payload: PrintPayload,
    output_format: FormatSelector,
    standalone_core: bool = False,
) -> int | None:
    if args.command not in UPDATE_CONTROL_COMMANDS:
        return None

    update_action_enum = _resolve("UpdateAction")
    update_action = update_action_enum.PLAN
    upgrade = args.command == "upgrade"
    from .support_control_update_progress import UpdateProgress

    progress = UpdateProgress(json_output=output_format(args) == "json", pending=os.environ.get("LOOPX_UPDATE_WORKER") != "1")
    try:
        if standalone_core and (args.rollback or args.update_action == "activate"):
            raise ValueError(_resolve("SPLIT_UPDATE_GUIDANCE"))
        if args.update_action == "activate":
            if upgrade or any((args.check, args.dry_run, args.execute, args.rollback,
                    args.repo, args.ref, args.archive_url, args.installed_doctor_json,
                    args.operation_id, args.source, args.allow_downgrade, args.background)):
                raise ValueError("use update activate only with --service, --port and --runtime-executable; no installation is performed")
            if args.port is not None and args.service != "chat":
                raise ValueError("--port requires update activate --service chat")
            if args.runtime_executable is not None and args.port is not None:
                raise ValueError("--runtime-executable cannot be combined with --port")
            from ..runtime_activation import activate_runtime_services
            options = {"runtime_executable": args.runtime_executable} if args.runtime_executable is not None else {}
            payload = activate_runtime_services(service=args.service or "all", port=args.port if args.port is not None else 8767, **options)
            print_payload(payload, output_format(args), lambda value:
                f"Managed service activation: {value['status']} ({value.get('reason') or 'verify service readiness'})")
            return 0 if payload.get("ok") else 1
        if any(getattr(args, name, None) is not None for name in ("service", "port", "runtime_executable")):
            raise ValueError("--service, --port and --runtime-executable require update activate")
        if args.update_action == "status":
            if any((args.check, args.dry_run, args.execute, args.rollback, args.repo, args.ref, args.archive_url,
                    getattr(args, "source", False), getattr(args, "allow_downgrade", False), getattr(args, "background", False))):
                raise ValueError("update status is read only; use only --operation-id to select an operation")
            from .update_operation import read_operation
            payload = read_operation(getattr(args, "operation_id", None))
            print_payload(payload, output_format(args), lambda value: f"Update {value.get('operation_id') or '—'}: {value['status']}")
            return 0 if payload.get("ok") else 1
        update_action = _resolve("resolve_update_action")(
            args.update_action,
            check=args.check,
            dry_run=args.dry_run,
            execute=args.execute,
        )
        if upgrade and not any((args.update_action, args.check, args.dry_run, args.execute, args.rollback)):
            update_action = update_action_enum.APPLY
        if args.timeout_seconds <= 0:
            raise ValueError("--timeout-seconds must be positive")
        if getattr(args, "operation_id", None):
            raise ValueError("--operation-id requires `update status`")
        if getattr(args, "background", False) and update_action is not update_action_enum.APPLY:
            raise ValueError("--background requires update apply or upgrade")
        if upgrade and args.rollback:
            raise ValueError("CLI rollback uses `loopx update --rollback`; App rollback uses Recovery & updates")
        if args.rollback and args.update_action:
            raise ValueError(
                "update rollback cannot be combined with check, plan, or apply"
            )
        if args.installed_doctor_json and update_action is not update_action_enum.CHECK:
            raise ValueError("--installed-doctor-json requires `loopx update check`")
        # Keep the original console's owning-entry refusal visible. Moving it
        # to python first would hide the still-running Windows .exe from that
        # guard and let pip uninstall the observer's locked launcher.
        windows_console = sys.platform == "win32" and isinstance(
            getattr(sys.modules["__main__"], "__loader__", None), zipimport.zipimporter)
        if (
            update_action is update_action_enum.APPLY and not standalone_core and not args.rollback
            and os.environ.get("LOOPX_UPDATE_WORKER") != "1" and not windows_console
        ):
            from .update_operation import start_or_observe, observe
            operation = start_or_observe(args, registry_path, registry_was_supplied=registry_was_supplied)
            progress.operation_id = operation["operation_id"]
            progress.stop()
            payload = operation if getattr(args, "background", False) else observe(
                operation["operation_id"], json_output=output_format(args) == "json")
            if getattr(args, "background", False):
                def renderer(value):
                    return f"Update {value['operation_id']}: {value['status']}\nRead back with loopx update status --operation-id {value['operation_id']}"
            elif upgrade:
                from .support_control_upgrade import render_upgrade_markdown
                renderer = render_upgrade_markdown
            else:
                renderer = _resolve("render_update_plan_markdown")
            print_payload(payload, output_format(args), renderer)
            return 0 if payload.get("ok") else 1
        if update_action is update_action_enum.APPLY:
            progress.report("Checking installation owner and update source")
        if args.rollback:
            selected_registry, selected_runtime = _selected_runtime_route(
                registry_path, args.runtime_root, registry_was_supplied=registry_was_supplied,
            )
            payload = _resolve("build_rollback_plan")(
                release_id=args.rollback, registry_path=selected_registry,
                runtime_root=str(selected_runtime),
            )
            payload = _resolve("execute_rollback_plan")(
                payload, timeout_seconds=args.timeout_seconds,
                registry_path=selected_registry, runtime_root=str(selected_runtime),
            )
        else:
            doctor_payload = None
            if args.installed_doctor_json:
                doctor_path = Path(args.installed_doctor_json).expanduser()
                loaded_doctor = json.loads(doctor_path.read_text(encoding="utf-8"))
                if not isinstance(loaded_doctor, dict):
                    raise ValueError(
                        "--installed-doctor-json must contain a JSON object"
                    )
                doctor_payload = loaded_doctor
            if upgrade:
                from .support_control_upgrade import build_upgrade_plan

                payload = build_upgrade_plan(
                    repo=args.repo, ref=args.ref, archive_url=args.archive_url,
                    action=update_action, doctor_payload=doctor_payload,
                    registry_path=registry_path, runtime_root=args.runtime_root,
                    build_from_source=getattr(args, "source", False),
                    allow_downgrade=getattr(args, "allow_downgrade", False),
                )
            else:
                payload = _resolve("build_update_plan")(
                    repo=args.repo,
                    ref=args.ref,
                    archive_url=args.archive_url,
                    action=update_action,
                    doctor_payload=doctor_payload,
                    registry_path=registry_path,
                    runtime_root=args.runtime_root,
                    build_from_source=getattr(args, "source", False),
                    allow_downgrade=getattr(args, "allow_downgrade", False),
                )
            if standalone_core and update_action is update_action_enum.APPLY and payload.get("plan", {}).get("apply_supported"):
                raise ValueError(_resolve("SPLIT_UPDATE_GUIDANCE"))
            payload["installed_doctor_source"] = (
                "explicit_json" if doctor_payload is not None else "current_runtime"
            )
            if update_action is update_action_enum.APPLY:
                selected = payload.get("source", {})
                lifecycle = payload.get("install_lifecycle", {})
                target = {
                    "channel": selected.get("ref"), "revision": selected.get("resolved_revision"),
                    "version": selected.get("artifact", {}).get("package_version"),
                    "distribution": selected.get("distribution"),
                } if lifecycle.get("owner") == "loopx_release_snapshot" else {
                    "owner": lifecycle.get("owner"), "driver": lifecycle.get("execution_driver"),
                    "resolution": "installation_owner",
                }
                progress.report({"stage": "target", "target": target})
            if update_action is update_action_enum.APPLY and payload.get("plan", {}).get(
                "apply_supported"
            ):
                from ..control_plane.heartbeat.installed_prompt_update import (
                    update_with_prompts,
                )
                selected_registry, selected_runtime = _selected_runtime_route(
                    registry_path, args.runtime_root, registry_was_supplied=registry_was_supplied,
                )
                payload = update_with_prompts(
                    payload, registry=selected_registry,
                    runtime_root=args.runtime_root,
                    timeout_seconds=args.timeout_seconds, runtime_update=partial(
                        _resolve("execute_update_plan"), registry_path=selected_registry, runtime_root=str(selected_runtime),
                        progress=progress.report,
                    ),
                )
                if upgrade:
                    from .support_control_upgrade import finish_upgrade

                    payload = finish_upgrade(payload, timeout_seconds=args.timeout_seconds, progress=progress.report)
    except Exception as exc:
        from .update_operation import ActiveUpdateConflict

        payload = {
            "ok": False,
            "schema_version": "loopx_update_plan_v0",
            "mode": "update",
            "requested_action": update_action.value,
            "check_only": update_action is update_action_enum.CHECK,
            "dry_run": update_action is not update_action_enum.APPLY,
            "execute_requested": update_action is update_action_enum.APPLY,
            "changes_applied": False,
            "error": str(exc),
            "recommended_action": (str(exc) if isinstance(exc, ActiveUpdateConflict)
                                   else "fix update planning or installation before retrying"),
        }
    finally:
        progress.stop()
    if update_action is update_action_enum.APPLY:
        payload["update_progress"] = dict(progress.snapshot(), status="succeeded" if payload.get("ok") else "failed")
    renderer = _resolve("render_update_plan_markdown")
    if upgrade:
        from .support_control_upgrade import render_upgrade_markdown

        renderer = render_upgrade_markdown
    print_payload(payload, output_format(args), renderer)
    return 0 if payload.get("ok") else 1
