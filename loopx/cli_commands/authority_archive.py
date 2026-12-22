"""Compact CLI transport for the TS-owned retained-authority archive contract."""
from __future__ import annotations

import argparse
import importlib
import shlex
from collections.abc import Callable
from pathlib import Path

_LAZY_IMPORTS: dict[str, tuple[str, str]] = {
    "EffectRuntimeResponseAmbiguous": ("..control_plane.effect_runtime", "EffectRuntimeResponseAmbiguous"),
    "effect_runtime_result": ("..control_plane.effect_runtime", "effect_runtime_result"),
    "resolve_runtime_root": ("..paths", "resolve_runtime_root"),
    "load_registry": ("..control_plane.projects.registry_codec", "load_registry"),
    "authority_upgrade_registries": ("..control_plane.goals.activation_service", "authority_upgrade_registries"),
    "authority_upgrade_roots": ("..control_plane.goals.activation_service", "authority_upgrade_roots"),
    "upgrade_goal_activation_registries": (
        "..control_plane.goals.activation_service",
        "upgrade_goal_activation_registries",
    ),
}


def _resolve(name: str) -> object:
    module_globals = globals()
    if name in module_globals:
        return module_globals[name]
    spec = _LAZY_IMPORTS.get(name)
    if spec is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    module_name, attr_name = spec
    return getattr(importlib.import_module(module_name, __package__), attr_name)


def __getattr__(name: str) -> object:
    return _resolve(name)


def __dir__() -> list[str]:
    return sorted(set(globals()) | set(_LAZY_IMPORTS))


def register_authority_archive_command(
    subparsers: argparse._SubParsersAction[argparse.ArgumentParser],
    add_subcommand_format: Callable[[argparse.ArgumentParser], None],
) -> None:
    parser = subparsers.add_parser(
        "authority-archive", help="Back up, audit, restore or migrate canonical local authority."
    )
    add_subcommand_format(parser)
    actions = parser.add_subparsers(dest="authority_archive_action", required=True)
    inspect = actions.add_parser("inspect", help="Identify store, archive or backup format from its content.")
    inspect.add_argument("--source", type=Path, required=True)
    upgrade = actions.add_parser("upgrade", help="Back up, verify and migrate local authority formats.")
    mode = upgrade.add_mutually_exclusive_group()
    mode.add_argument("--execute", action="store_true")
    upgrade.add_argument("--all-known", action="store_true", help="Include runtime roots of registered projects.")
    mode.add_argument("--require-current", action="store_true", help="Fail if a format upgrade is needed; never write.")
    receipt = actions.add_parser("restore-receipt", help="Read an isolated restore's historical completion receipt without replaying or auditing history.")
    receipt.add_argument("--goal-id", required=True)
    receipt.add_argument("--destination", type=Path, required=True)
    receipt.add_argument("--provider", choices=("file", "sqlite"), required=True)
    receipt.add_argument("--archive-sha256", required=True)
    for name in ("plan-migration", "migrate"):
        action = actions.add_parser(name, help="Review or execute a quiescent File/SQLite provider migration.")
        action.add_argument("--goal-id", required=True)
        action.add_argument("--plan", type=Path, required=True)
        if name == "plan-migration":
            action.add_argument("--provider", choices=("file", "sqlite"), required=True)
        else:
            action.add_argument("--plan-sha256", required=True)
            action.add_argument("--execute", action="store_true", help="Publish the verified provider; otherwise preview.")
    for name in ("export", "verify", "restore", "audit"):
        action = actions.add_parser(name)
        action.add_argument("--archive", type=Path, required=True)
        if name != "verify":
            action.add_argument("--goal-id", required=True)
        if name == "audit":
            action.add_argument("--archive-sha256", required=True)
            action.add_argument("--destination", type=Path,
                                help="Audit an isolated restore directory; otherwise audit the selected runtime provider.")
            action.add_argument("--allow-newer-head", action="store_true",
                                help="Verify only the retained archive prefix, permitting later target commits.")
        if name == "restore":
            action.add_argument("--destination", type=Path, required=True)
            action.add_argument("--provider", choices=("file", "sqlite"), required=True)
            action.add_argument("--archive-sha256", required=True)
            action.add_argument("--execute", action="store_true",
                                help="Restore into a new isolated directory; otherwise preview.")


def handle_authority_archive_command(
    args: argparse.Namespace, *, registry_path: Path, runtime_root_arg: str | None,
    print_payload: Callable[[dict[str, object], str, Callable[[dict[str, object]], str]], None],
    output_format: Callable[..., str],
) -> int | None:
    if args.command != "authority-archive":
        return None
    try:
        request: dict[str, object] = {
            "schema_version": "loopx_authority_archive_admin_request_v0",
            "action": args.authority_archive_action,
        }
        if args.authority_archive_action == "inspect":
            request["source"] = str(args.source.expanduser().resolve())
        elif args.authority_archive_action == "upgrade":
            registries = _resolve("authority_upgrade_registries")(
                registry_path, runtime_root_arg, all_known=args.all_known)
            activation_plan = _resolve("upgrade_goal_activation_registries")(registries, execute=False)
            request.update(runtime_roots=_resolve("authority_upgrade_roots")(
                registry_path, runtime_root_arg, all_known=args.all_known), execute=args.execute)
        elif args.authority_archive_action in {"plan-migration", "migrate"}:
            request.update(goal_id=args.goal_id, plan=str(args.plan.expanduser().resolve()),
                           runtime_root=str(_resolve("resolve_runtime_root")(_resolve("load_registry")(registry_path), runtime_root_arg,
                                                                 registry_path=registry_path)))
            if args.authority_archive_action == "plan-migration":
                request["provider"] = args.provider
            else:
                request.update(plan_sha256=args.plan_sha256, execute=args.execute)
        elif args.authority_archive_action != "restore-receipt":
            request["archive"] = str(args.archive.expanduser().resolve())
        if args.authority_archive_action == "export":
            request.update(goal_id=args.goal_id, runtime_root=str(_resolve("resolve_runtime_root")(
                _resolve("load_registry")(registry_path), runtime_root_arg, registry_path=registry_path)))
        elif args.authority_archive_action in {"restore", "restore-receipt"}:
            request.update(goal_id=args.goal_id, destination=str(args.destination.expanduser().resolve()),
                           provider=args.provider, archive_sha256=args.archive_sha256)
            if args.authority_archive_action == "restore":
                request["execute"] = args.execute
        elif args.authority_archive_action == "audit":
            request.update(goal_id=args.goal_id, archive_sha256=args.archive_sha256,
                           allow_newer_head=args.allow_newer_head)
            if args.destination is not None:
                request["destination"] = str(args.destination.expanduser().resolve())
            else:
                request["runtime_root"] = str(_resolve("resolve_runtime_root")(
                    _resolve("load_registry")(registry_path), runtime_root_arg, registry_path=registry_path))
        result = _resolve("effect_runtime_result")(
            "coordination.authority_archive.manage", request, timeout=300.0, retry_safe=False
        )
        if args.authority_archive_action == "upgrade" and result.get("status") != "failed":
            result["goal_activation_upgrade"] = (
                _resolve("upgrade_goal_activation_registries")(registries, execute=True)
                if args.execute else activation_plan
            )
            if args.require_current and any(
                row["status"] == "planned"
                for row in activation_plan["results"]
            ):
                result.update(status="failed", reason="Goal activation metadata upgrade required before activating this runtime.")
    except (OSError, RuntimeError, ValueError) as error:
        uncertain = args.authority_archive_action == "migrate" and args.execute
        result = {"status": "failed", "reason": str(error),
                  "authority_changed": None if uncertain else False}
        if uncertain:
            result.update(reason_code="migration_outcome_unknown", requires_same_plan_retry=True)
        elif (isinstance(error, _resolve("EffectRuntimeResponseAmbiguous"))
              and args.authority_archive_action == "restore" and args.execute):
            result.update(status="outcome_unknown", reason_code="restore_outcome_unknown",
                          destination_is_active=False, automatic_retry_performed=False,
                          recovery_command=["loopx", "--format", "json", "authority-archive", "restore-receipt",
                                            "--goal-id", args.goal_id, "--destination", str(args.destination.expanduser().resolve()),
                                            "--provider", args.provider, "--archive-sha256", args.archive_sha256])
    if (args.authority_archive_action == "upgrade" and args.require_current
            and any(row.get("status") == "planned" for row in result.get("results", []))):
        result.update(status="failed", reason="Authority format upgrade required before activating this runtime.")
    recovery = result.get("recovery_command")
    recovery_hint = "\nRecovery command: " + shlex.join(recovery) if isinstance(recovery, list) else ""
    print_payload(result, output_format(args), lambda value: (
        f"Authority archive: {value.get('status')}\n"
        f"{value.get('reason', 'Authority changed: ' + str(value.get('authority_changed')))}\n"
        f"Plan digest: {value.get('plan_sha256', 'not applicable')}\n"
        f"{value.get('audit', '')}{recovery_hint}"
    ))
    return 1 if result.get("status") in {"failed", "outcome_unknown"} else 0
