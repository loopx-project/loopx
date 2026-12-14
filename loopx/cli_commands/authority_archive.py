"""Compact CLI transport for the TS-owned retained-authority archive contract."""
from __future__ import annotations

import argparse
import shlex
from collections.abc import Callable
from pathlib import Path

from ..control_plane.effect_runtime import EffectRuntimeResponseAmbiguous, effect_runtime_result
from ..paths import resolve_runtime_root, validate_goal_id_path_segment
from ..control_plane.projects.registry_codec import load_registry
from ..control_plane.goals.activation_service import (
    authority_upgrade_registries,
    authority_upgrade_roots,
    upgrade_goal_activation_registries,
)


def _require_non_empty_text(value: str, flag: str) -> str:
    text = str(value).strip()
    if not text:
        raise ValueError(f"{flag} must not be empty")
    return text


def _expand_non_empty_path(value: str | Path, flag: str) -> Path:
    text = str(value)
    if not text.strip():
        raise ValueError(f"{flag} must be a non-empty path")
    try:
        return Path(text).expanduser()
    except RuntimeError as exc:
        raise ValueError(f"{flag} could not expand home directory: {exc}") from exc


def _validate_path_ancestors(path: Path, flag: str) -> Path:
    for parent in path.parents:
        if parent.is_symlink() and not parent.is_dir():
            raise ValueError(f"{flag} parent symlink target is not an existing directory")
        if parent.exists() and not parent.is_dir():
            raise ValueError(f"{flag} parent path must be a directory")
    return path


def _validate_directory_target(path: Path, flag: str) -> Path:
    if path.is_symlink() and not path.is_dir():
        raise ValueError(f"{flag} symlink target is not an existing directory")
    if path.exists() and not path.is_dir():
        raise ValueError(f"{flag} must be a directory, not a file")
    return _validate_path_ancestors(path, flag)


def _require_resolved_path(value: str | Path, flag: str) -> Path:
    expanded = _expand_non_empty_path(value, flag)
    if expanded.is_symlink() and not expanded.exists():
        raise ValueError(f"{flag} symlink target does not exist")
    _validate_path_ancestors(expanded, flag)
    return expanded.resolve()


def _resolve_archive_runtime_root(
    registry_path: Path,
    runtime_root_arg: str | None,
) -> Path:
    if runtime_root_arg is not None:
        _expand_non_empty_path(runtime_root_arg, "--runtime-root")
        try:
            resolved = resolve_runtime_root({}, runtime_root_arg, registry_path=registry_path)
        except RuntimeError as exc:
            raise ValueError(f"--runtime-root could not expand home directory: {exc}") from exc
        return _validate_directory_target(resolved, "--runtime-root")
    registry = load_registry(registry_path)
    raw_declared = registry.get("common_runtime_root") if isinstance(registry, dict) else None
    if raw_declared is not None:
        if not isinstance(raw_declared, (str, Path)):
            raise ValueError("common_runtime_root must be a path string")
        declared_text = str(raw_declared)
        if declared_text and not declared_text.strip():
            raise ValueError("common_runtime_root must not be whitespace-only")
    try:
        resolved = resolve_runtime_root(registry, None, registry_path=registry_path)
    except RuntimeError as exc:
        raise ValueError(f"common_runtime_root could not expand home directory: {exc}") from exc
    return _validate_directory_target(resolved, "common_runtime_root")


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
    inspect.add_argument("--source", required=True)
    upgrade = actions.add_parser("upgrade", help="Back up, verify and migrate local authority formats.")
    mode = upgrade.add_mutually_exclusive_group()
    mode.add_argument("--execute", action="store_true")
    upgrade.add_argument("--all-known", action="store_true", help="Include runtime roots of registered projects.")
    mode.add_argument("--require-current", action="store_true", help="Fail if a format upgrade is needed; never write.")
    receipt = actions.add_parser("restore-receipt", help="Read an isolated restore's historical completion receipt without replaying or auditing history.")
    receipt.add_argument("--goal-id", required=True)
    receipt.add_argument("--destination", required=True)
    receipt.add_argument("--provider", choices=("file", "sqlite"), required=True)
    receipt.add_argument("--archive-sha256", required=True)
    for name in ("plan-migration", "migrate"):
        action = actions.add_parser(name, help="Review or execute a quiescent File/SQLite provider migration.")
        action.add_argument("--goal-id", required=True)
        action.add_argument("--plan", required=True)
        if name == "plan-migration":
            action.add_argument("--provider", choices=("file", "sqlite"), required=True)
        else:
            action.add_argument("--plan-sha256", required=True)
            action.add_argument("--execute", action="store_true", help="Publish the verified provider; otherwise preview.")
    for name in ("export", "verify", "restore", "audit"):
        action = actions.add_parser(name)
        action.add_argument("--archive", required=True)
        if name != "verify":
            action.add_argument("--goal-id", required=True)
        if name == "audit":
            action.add_argument("--archive-sha256", required=True)
            action.add_argument("--destination",
                                help="Audit an isolated restore directory; otherwise audit the selected runtime provider.")
            action.add_argument("--allow-newer-head", action="store_true",
                                help="Verify only the retained archive prefix, permitting later target commits.")
        if name == "restore":
            action.add_argument("--destination", required=True)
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
    migration_dispatched = False
    validated_goal_id: str | None = None
    resolved_destination: Path | None = None
    validated_archive_sha256: str | None = None
    try:
        if runtime_root_arg is not None:
            _expand_non_empty_path(runtime_root_arg, "--runtime-root")
        request: dict[str, object] = {
            "schema_version": "loopx_authority_archive_admin_request_v0",
            "action": args.authority_archive_action,
        }
        if args.authority_archive_action == "inspect":
            request["source"] = str(_require_resolved_path(args.source, "--source"))
        elif args.authority_archive_action == "upgrade":
            registries = authority_upgrade_registries(
                registry_path, runtime_root_arg, all_known=args.all_known)
            activation_plan = upgrade_goal_activation_registries(registries, execute=False)
            request.update(runtime_roots=authority_upgrade_roots(
                registry_path, runtime_root_arg, all_known=args.all_known), execute=args.execute)
        elif args.authority_archive_action in {"plan-migration", "migrate"}:
            validated_goal_id = validate_goal_id_path_segment(str(args.goal_id))
            plan_path = _require_resolved_path(args.plan, "--plan")
            runtime_root = _resolve_archive_runtime_root(registry_path, runtime_root_arg)
            request.update(goal_id=validated_goal_id, plan=str(plan_path),
                           runtime_root=str(runtime_root))
            if args.authority_archive_action == "plan-migration":
                request["provider"] = args.provider
            else:
                request.update(
                    plan_sha256=_require_non_empty_text(args.plan_sha256, "--plan-sha256"),
                    execute=args.execute,
                )
        elif args.authority_archive_action != "restore-receipt":
            request["archive"] = str(_require_resolved_path(args.archive, "--archive"))
        if args.authority_archive_action == "export":
            validated_goal_id = validate_goal_id_path_segment(str(args.goal_id))
            runtime_root = _resolve_archive_runtime_root(registry_path, runtime_root_arg)
            request.update(goal_id=validated_goal_id, runtime_root=str(runtime_root))
        elif args.authority_archive_action in {"restore", "restore-receipt"}:
            validated_goal_id = validate_goal_id_path_segment(str(args.goal_id))
            resolved_destination = _require_resolved_path(args.destination, "--destination")
            validated_archive_sha256 = _require_non_empty_text(
                args.archive_sha256, "--archive-sha256"
            )
            request.update(goal_id=validated_goal_id, destination=str(resolved_destination),
                           provider=args.provider, archive_sha256=validated_archive_sha256)
            if args.authority_archive_action == "restore":
                request["execute"] = args.execute
        elif args.authority_archive_action == "audit":
            validated_goal_id = validate_goal_id_path_segment(str(args.goal_id))
            validated_archive_sha256 = _require_non_empty_text(
                args.archive_sha256, "--archive-sha256"
            )
            request.update(goal_id=validated_goal_id, archive_sha256=validated_archive_sha256,
                           allow_newer_head=args.allow_newer_head)
            if args.destination is not None:
                resolved_destination = _require_resolved_path(args.destination, "--destination")
                request["destination"] = str(resolved_destination)
            else:
                runtime_root = _resolve_archive_runtime_root(registry_path, runtime_root_arg)
                request["runtime_root"] = str(runtime_root)
        migration_dispatched = args.authority_archive_action == "migrate" and args.execute
        result = effect_runtime_result(
            "coordination.authority_archive.manage", request, timeout=300.0, retry_safe=False
        )
        if args.authority_archive_action == "upgrade" and result.get("status") != "failed":
            result["goal_activation_upgrade"] = (
                upgrade_goal_activation_registries(registries, execute=True)
                if args.execute else activation_plan
            )
            if args.require_current and any(
                row["status"] == "planned"
                for row in activation_plan["results"]
            ):
                result.update(status="failed", reason="Goal activation metadata upgrade required before activating this runtime.")
    except (OSError, RuntimeError, ValueError) as error:
        uncertain = migration_dispatched
        result = {"status": "failed", "reason": str(error),
                  "authority_changed": None if uncertain else False}
        if uncertain:
            result.update(reason_code="migration_outcome_unknown", requires_same_plan_retry=True)
        elif (isinstance(error, EffectRuntimeResponseAmbiguous)
              and args.authority_archive_action == "restore" and args.execute
              and validated_goal_id is not None and resolved_destination is not None
              and validated_archive_sha256 is not None):
            result.update(status="outcome_unknown", reason_code="restore_outcome_unknown",
                          destination_is_active=False, automatic_retry_performed=False,
                          recovery_command=["loopx", "--format", "json", "authority-archive", "restore-receipt",
                                            "--goal-id", validated_goal_id, "--destination", str(resolved_destination),
                                            "--provider", args.provider, "--archive-sha256", validated_archive_sha256])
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
