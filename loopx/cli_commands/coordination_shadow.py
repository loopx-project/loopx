from __future__ import annotations

import argparse
import hashlib
import json
from collections.abc import Callable
from pathlib import Path

from ..agent_registry import registered_agent_ids_for_goal

from ..control_plane.coordination.authority_source_capture import build_runtime_shadow_source_snapshot
from ..control_plane.coordination.configuration import resolve_coordination_runtime_shadow_config
from ..control_plane.coordination.promotion_review import execute_reviewed_coordination_promotion
from ..control_plane.coordination.shadow_goal_scope import shadow_goal_scope
from ..control_plane.projects.registry_codec import load_project_registry
from ..paths import resolve_runtime_root, validate_goal_id_path_segment
from ..registry import find_registry_goal
from ..control_plane.goals.state_resolution import resolve_goal_state


PrintPayload = Callable[
    [dict[str, object], str, Callable[[dict[str, object]], str]], None
]


def register_coordination_shadow_command(
    subparsers: argparse._SubParsersAction[argparse.ArgumentParser],
    add_subcommand_format: Callable[[argparse.ArgumentParser], None],
) -> None:
    parser = subparsers.add_parser(
        "coordination-shadow",
        help="Inspect or bootstrap the default-off Stage 2C file shadow.",
    )
    add_subcommand_format(parser)
    actions = parser.add_subparsers(
        dest="coordination_shadow_command",
        required=True,
    )
    for name, help_text in (
        ("inspect", "Compare the current legacy projection with the file shadow."),
        ("inspect-source", "Inventory old Markdown Todos, retained leases and original capture artifacts without enabling a shadow or importing."),
        (
            "qualify",
            "Validate bounded parity and transaction coverage for the active outbox lineage.",
        ),
        (
            "read-candidate",
            "Read one Todo from a freshly qualified bounded file shadow.",
        ),
        (
            "promote",
            "Preview or explicitly apply the reviewed whole-Goal coordination-authority cutover.",
        ),
        (
            "bootstrap",
            "Import the current legacy projection into an empty file shadow.",
        ),
        ("rollback", "Quarantine one exact pre-promotion file shadow lineage."),
        ("recover-promotion", "Read back or recover an already-fenced saved promotion without reading legacy Markdown."),
        ("prepare-import", "Save a reviewed complete cold-source import and verified existing backup; does not stop writers or import."),
        ("apply-import", "Import the original reviewed cold source after explicit writer/Host stop confirmation."),
        ("recover-import", "Recover only the original fenced cold import, without reading Markdown."),
    ):
        action = actions.add_parser(name, help=help_text)
        action.add_argument("--goal-id", required=True)
        if name not in {"recover-promotion", "apply-import", "recover-import"}:
            action.add_argument("--project")
            action.add_argument("--state-file")
        if name in {"bootstrap", "rollback", "promote", "recover-promotion"}:
            action.add_argument(
                "--execute",
                action="store_true",
                help="Execute the administrative effect; otherwise preview only.",
            )
        if name in {"promote", "recover-promotion"}:
            action.add_argument("--reviewed-plan", required=name == "recover-promotion",
                help="Saved successful promotion preview or its exact reviewed_plan envelope. The plan owns operation and qualification policy.")
        if name == "rollback":
            selector = action.add_mutually_exclusive_group(required=True)
            selector.add_argument(
                "--provider-revision",
                help="Exact file shadow revision observed by inspect.",
            )
            selector.add_argument("--bootstrap-operation-id", help="Exact pending bootstrap operation to abort and archive.")
        if name == "qualify":
            action.add_argument(
                "--minimum-operations",
                type=int,
                default=3,
                help="Minimum verified primary mutations in this bounded lineage (default: 3).",
            )
            action.add_argument(
                "--require-event-kind",
                action="append",
                default=[],
                help="Required verified outbox write class; repeat for multiple classes.",
            )
        if name == "promote":
            action.add_argument(
                "--minimum-operations",
                type=int,
                default=None,
                help="Minimum verified primary mutations in the selected lineage (default: 3).",
            )
            action.add_argument(
                "--require-event-kind",
                action="append",
                default=[],
                help="Required verified outbox write class; repeat for multiple classes.",
            )
            action.add_argument(
                "--handoff-mode-migration",
                choices=("preserve", "hard_lease"),
                help=(
                    "Explicitly preserve the source handoff mode or migrate it to hard_lease "
                    "inside the reviewed authority cutover. The default preserves ownership "
                    "policy; provider promotion does not enable hard leases."
                ),
            )
        if name == "read-candidate":
            action.add_argument(
                "--todo-id",
                required=True,
                help="Exact Todo identity to read from the parity-matched file head.",
            )
        if name == "prepare-import":
            action.add_argument("--operation-id", required=True)
            action.add_argument("--backup-manifest",
                help=("Existing private backup manifest. Omit to create or replay a scoped "
                      "local-authority migration backup that excludes unrelated artifacts."))
            action.add_argument("--provider", choices=("file", "sqlite"), required=True)
            action.add_argument("--target-handoff-mode", choices=("soft_claim", "hard_lease"), required=True)
        if name in {"apply-import", "recover-import"}:
            action.add_argument("--operation-id", required=True)
            action.add_argument("--plan-sha256", required=True)
            action.add_argument("--execute", action="store_true", required=True,
                help="Explicitly execute this original reviewed administrative operation.")
        if name == "apply-import":
            action.add_argument("--writers-stopped", action="store_true", required=True,
                help="Attest that the original writers and attached Hosts are stopped; expiry and an idle lock are insufficient.")


def _projection_version(projection: dict[str, object]) -> str:
    payload = json.dumps(
        projection,
        ensure_ascii=False,
        separators=(",", ":"),
        sort_keys=True,
    ).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


def _render(payload: dict[str, object]) -> str:
    lines = [
        "# Coordination Shadow",
        "",
        f"- ok: `{str(bool(payload.get('ok'))).lower()}`",
        f"- action: `{payload.get('action')}`",
        f"- goal_id: `{payload.get('goal_id')}`",
        f"- executed: `{str(bool(payload.get('executed'))).lower()}`",
    ]
    configuration = payload.get("configuration")
    if isinstance(configuration, dict):
        lines.append(f"- configuration: `{configuration.get('reason_code')}`")
    inventory = payload.get("source_inventory")
    if isinstance(inventory, dict):
        lines.extend([
            f"- source_inventory: `{inventory.get('status')}`",
            f"- active_todos: `{inventory.get('active_todo_count')}`",
            f"- archived_todos: `{inventory.get('archived_todo_count')}`",
            f"- retained_lease_files: `{inventory.get('lease_file_count')}`",
            f"- leases_requiring_settlement: `{inventory.get('leases_requiring_settlement')}`",
            "- import_ready: `false` — writer/Host stop and outbox reconciliation remain unverified.",
        ])
        if inventory.get("reason"):
            lines.append(f"- reason: {inventory['reason']}")
    inspection = payload.get("inspection")
    if isinstance(inspection, dict):
        lines.extend(
            [
                f"- parity: `{inspection.get('status')}`",
                f"- decision_read_from_shadow: `{inspection.get('decision_read_from_shadow')}`",
            ]
        )
    bootstrap = payload.get("bootstrap")
    if isinstance(bootstrap, dict):
        lines.append(f"- bootstrap: `{bootstrap.get('status')}`")
    rollback = payload.get("rollback")
    if isinstance(rollback, dict):
        lines.append(f"- rollback: `{rollback.get('status')}`")
    qualification = payload.get("qualification")
    if isinstance(qualification, dict):
        lines.append(f"- qualification: `{qualification.get('status')}`")
    read_candidate = payload.get("read_candidate")
    if isinstance(read_candidate, dict):
        lines.extend(
            [
                f"- read_candidate: `{read_candidate.get('status')}`",
                f"- read_candidate_qualified: `{read_candidate.get('read_candidate_qualified')}`",
            ]
        )
    promotion = payload.get("promotion")
    if isinstance(promotion, dict):
        lines.extend(
            [
                f"- promotion: `{promotion.get('status')}`",
                f"- promotion_ready: `{promotion.get('promotion_ready')}`",
                f"- legacy_writer_fenced: `{promotion.get('legacy_writer_fenced')}`",
            ]
        )
    cold_import = payload.get("cold_import")
    if isinstance(cold_import, dict):
        for field in (
            "status", "reason_code", "operation_id", "plan_path", "plan_sha256", "target_provider",
            "target_handoff_mode",
            "legacy_writer_fenced", "execution_authority_granted",
            "coordination_source_backup_verified", "complete_goal_backup_verified",
        ):
            if field in cold_import:
                lines.append(f"- {field}: `{cold_import[field]}`")
    bounded = qualification if isinstance(qualification, dict) else read_candidate
    if isinstance(bounded, dict) and bounded.get("scope") == "bounded":
        lines.extend([
            "- qualification_scope: `bounded`",
            f"- sustained_parity_verdict: `{bounded.get('sustained_parity_verdict')}`",
        ])
        policy = bounded.get("policy")
        if isinstance(policy, dict):
            lines.append(f"- minimum_primary_mutations: `{policy.get('minimum_operations')}`")
    error = payload.get("error")
    if error:
        lines.append(f"- error: `{error}`")
    return "\n".join(lines)


def _require_non_blank(value: object, flag: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{flag} must not be empty")
    return value


def _expand_path(value: object, flag: str) -> Path:
    text = str(value) if isinstance(value, (str, Path)) else ""
    if not text.strip():
        raise ValueError(f"{flag} must be a non-empty path")
    try:
        return Path(text).expanduser()
    except RuntimeError as exc:
        raise ValueError(f"{flag} could not expand home directory: {exc}") from exc


def _validate_resolved_path(path: Path, flag: str, *, expect_dir: bool) -> Path:
    absolute = path if path.is_absolute() else Path.cwd() / path
    current = Path(absolute.anchor)
    missing_stack: list[str] = []
    parts = [part for part in absolute.parts[1:] if part not in ("", ".")]
    for index, part in enumerate(parts):
        if part == "..":
            if missing_stack:
                missing_stack.pop()
            else:
                current = current.parent
            continue
        if missing_stack:
            missing_stack.append(part)
            continue
        is_final = index == len(parts) - 1
        next_path = current / part
        if next_path.is_symlink():
            if not next_path.exists():
                msg = (
                    f"{flag} must not be a broken symbolic link"
                    if is_final
                    else f"{flag} parent must not be a broken symbolic link"
                )
                raise ValueError(msg)
            target = next_path.resolve()
            if is_final and not expect_dir:
                if target.is_dir():
                    raise ValueError(f"{flag} must be a file path, not a directory")
                current = target
            else:
                if not target.is_dir():
                    msg = (
                        f"{flag} must be a directory path, not a regular file"
                        if is_final
                        else f"{flag} parent must be a directory, not a regular file"
                    )
                    raise ValueError(msg)
                current = target
        elif next_path.exists():
            if is_final and not expect_dir:
                if next_path.is_dir():
                    raise ValueError(f"{flag} must be a file path, not a directory")
                current = next_path
            else:
                if not next_path.is_dir():
                    msg = (
                        f"{flag} must be a directory path, not a regular file"
                        if is_final
                        else f"{flag} parent must be a directory, not a regular file"
                    )
                    raise ValueError(msg)
                current = next_path
        else:
            missing_stack.append(part)
    if not missing_stack and current.exists():
        if expect_dir and not current.is_dir():
            raise ValueError(f"{flag} must be a directory path, not a regular file")
        if not expect_dir and current.is_dir():
            raise ValueError(f"{flag} must be a file path, not a directory")
    for part in missing_stack:
        current = current / part
    return current


def _resolve_file_arg(value: object, flag: str) -> Path | None:
    if value is None:
        return None
    return _validate_resolved_path(_expand_path(value, flag), flag, expect_dir=False)


def _resolve_dir_arg(value: object, flag: str) -> Path | None:
    if value is None:
        return None
    return _validate_resolved_path(_expand_path(value, flag), flag, expect_dir=True)


def _validate_command_inputs(
    args: argparse.Namespace,
    *,
    registry_path: Path,
    runtime_root_arg: str | None,
) -> tuple[str, Path, Path | None, Path | None, Path | None, Path | None]:
    goal_id = validate_goal_id_path_segment(
        _require_non_blank(args.goal_id, "--goal-id")
    )
    resolved_registry = _resolve_file_arg(registry_path, "--registry")
    assert resolved_registry is not None
    if runtime_root_arg is not None:
        _resolve_dir_arg(runtime_root_arg, "--runtime-root")
    project_override = _resolve_dir_arg(getattr(args, "project", None), "--project")
    state_file_override = _resolve_file_arg(getattr(args, "state_file", None), "--state-file")
    reviewed_path = _resolve_file_arg(getattr(args, "reviewed_plan", None), "--reviewed-plan")
    backup_manifest = _resolve_file_arg(getattr(args, "backup_manifest", None), "--backup-manifest")
    action = args.coordination_shadow_command
    if action in {"prepare-import", "apply-import", "recover-import"}:
        _require_non_blank(getattr(args, "operation_id", None), "--operation-id")
    if action in {"apply-import", "recover-import"}:
        _require_non_blank(getattr(args, "plan_sha256", None), "--plan-sha256")
    if action == "read-candidate":
        _require_non_blank(getattr(args, "todo_id", None), "--todo-id")
    if action == "rollback":
        if getattr(args, "provider_revision", None) is not None:
            _require_non_blank(args.provider_revision, "--provider-revision")
        if getattr(args, "bootstrap_operation_id", None) is not None:
            _require_non_blank(args.bootstrap_operation_id, "--bootstrap-operation-id")
    if action in {"qualify", "promote"}:
        min_ops = getattr(args, "minimum_operations", None)
        if min_ops is not None and min_ops <= 0:
            raise ValueError("--minimum-operations must be a positive integer")
        if any(not str(kind).strip() for kind in (getattr(args, "require_event_kind", None) or [])):
            raise ValueError("--require-event-kind must not be empty")
    return goal_id, resolved_registry, project_override, state_file_override, reviewed_path, backup_manifest


def handle_coordination_shadow_command(
    args: argparse.Namespace,
    *,
    registry_path: Path,
    runtime_root_arg: str | None,
    output_format: Callable[..., str],
    print_payload: PrintPayload,
) -> int | None:
    if args.command != "coordination-shadow":
        return None
    try:
        (
            goal_id,
            resolved_registry,
            project_override,
            state_file_override,
            reviewed_path,
            backup_manifest,
        ) = _validate_command_inputs(
            args,
            registry_path=registry_path,
            runtime_root_arg=runtime_root_arg,
        )
        registry = load_project_registry(resolved_registry)
        goal = find_registry_goal(registry, goal_id)
        if goal is None:
            raise ValueError(f"goal {goal_id!r} is not present in the registry")
        runtime_root = resolve_runtime_root(registry, runtime_root_arg, registry_path=resolved_registry)
        _resolve_dir_arg(runtime_root, "--runtime-root")
        if args.coordination_shadow_command in {"prepare-import", "apply-import", "recover-import"}:
            # Backup/source codecs bind physical Host paths. Resolve aliases at
            # this IO boundary, retaining the same identity across all phases.
            runtime_root = runtime_root.resolve()
            from ..control_plane.coordination.local_authority_shadow_projection import source_effect_runtime_result
            request = {"schema_version": "loopx_cold_source_import_request_v0",
                "runtime_root": str(runtime_root.expanduser().absolute()), "goal_id": goal_id,
                "operation_id": args.operation_id}
            if args.coordination_shadow_command == "prepare-import":
                from ..control_plane.coordination.cold_source_backup import (
                    create_cold_source_backup, read_cold_source_backup,
                )
                _, project, state_path = resolve_goal_state(registry=registry, goal_id=goal_id,
                    project_override=project_override, state_file_override=state_file_override)
                projection, snapshot = build_runtime_shadow_source_snapshot(goal=goal,
                    runtime_root=runtime_root, state_path=state_path, registry_path=resolved_registry,
                    include_all_archived_todos=True)
                source_paths = [
                    Path(snapshot["state_path"]), Path(snapshot["registry_source"]["path"]),
                    *(Path(item["path"]) for item in snapshot["evidence_files"]),
                    runtime_root / "goals" / goal_id / "task-leases",
                ]
                source_backup = (read_cold_source_backup(backup_manifest,
                    source_paths=source_paths,
                    workspace=runtime_root / "authority-transition" / "migration-work" / goal_id)
                    if backup_manifest is not None else
                    create_cold_source_backup(project=Path(project), runtime_root=runtime_root,
                        registry_path=resolved_registry.resolve(), goal_id=goal_id,
                        operation_id=args.operation_id, source_paths=source_paths))
                request.update(action="prepare", projection=projection, source_snapshot=snapshot,
                    target_handoff_mode=args.target_handoff_mode, target_provider=args.provider,
                    source_backup=source_backup)
            else:
                request.update(action="apply" if args.coordination_shadow_command == "apply-import" else "recover",
                    expected_plan_sha256=args.plan_sha256)
                if args.coordination_shadow_command == "apply-import":
                    request["writers_stopped"] = args.writers_stopped
            result = source_effect_runtime_result("coordination.cold_source.import", request,
                retry_safe=False, timeout=300.0)
            payload = {"ok": result.get("status") in {"prepared", "applied", "recovered", "replayed"},
                "schema_version": "loopx_coordination_shadow_admin_v0",
                "action": args.coordination_shadow_command, "goal_id": goal_id,
                "executed": result.get("executed") is True, "cold_import": result,
                "decision_read_from_shadow": False}
            print_payload(payload, output_format(args), _render)
            return 0 if payload["ok"] else 1
        reviewed_plan = None
        if reviewed_path is not None:
            reviewed_plan = json.loads(reviewed_path.read_text(encoding="utf-8"))
            if not isinstance(reviewed_plan, dict):
                raise ValueError("reviewed promotion plan must be a JSON object")
        if args.coordination_shadow_command == "recover-promotion":
            if reviewed_plan is None:
                raise ValueError("promotion recovery requires --reviewed-plan")
            promotion = execute_reviewed_coordination_promotion(
                reviewed_plan=reviewed_plan, runtime_root=runtime_root, goal_id=goal_id,
                action="recover", execute=bool(args.execute),
            )
            payload = {
                "ok": promotion.get("status") in {"recovery_ready", "applied", "replayed", "recovered"},
                "schema_version": "loopx_coordination_shadow_admin_v0",
                "action": "recover-promotion", "goal_id": goal_id,
                "executed": promotion.get("executed") is True, "promotion": promotion,
                "decision_read_from_shadow": False,
            }
            print_payload(payload, output_format(args), _render)
            return 0 if payload["ok"] else 1
        if args.coordination_shadow_command == "inspect-source":
            from ..control_plane.coordination.local_authority_shadow_projection import source_effect_runtime_result

            _, _, state_path = resolve_goal_state(registry=registry, goal_id=goal_id,
                project_override=project_override, state_file_override=state_file_override)
            projection, snapshot = build_runtime_shadow_source_snapshot(goal=goal,
                runtime_root=runtime_root, state_path=state_path, registry_path=resolved_registry,
                include_all_archived_todos=True)
            inventory = source_effect_runtime_result("coordination.source.inspect", {
                "schema_version": "loopx_cold_source_inspection_request_v0",
                "runtime_root": str(runtime_root.expanduser().absolute()), "goal_id": goal_id,
                "projection": projection, "source_snapshot": snapshot,
            })
            payload = {"ok": inventory.get("status") == "inspected",
                "schema_version": "loopx_coordination_shadow_admin_v0",
                "action": "inspect-source", "goal_id": goal_id,
                "executed": False, "source_inventory": inventory,
                "decision_read_from_shadow": False}
            print_payload(payload, output_format(args), _render)
            return 0 if payload["ok"] else 1
        if reviewed_plan is not None and (
            args.minimum_operations is not None or args.require_event_kind
        ):
            raise ValueError("--reviewed-plan owns qualification policy; omit --minimum-operations and --require-event-kind")
        config = resolve_coordination_runtime_shadow_config(goal)
        if not config.enabled:
            payload = {
                "ok": False,
                "schema_version": "loopx_coordination_shadow_admin_v0",
                "action": args.coordination_shadow_command,
                "goal_id": goal_id,
                "executed": False,
                "configuration": {
                    "enabled": False,
                    "provider": config.provider,
                    "reason_code": config.reason_code,
                },
                "error": "coordination shadow is not explicitly enabled for this goal",
                "error_code": "coordination_shadow_not_enabled",
                "decision_read_from_shadow": False,
            }
            print_payload(payload, output_format(args), _render)
            return 1

        _, _, state_path = resolve_goal_state(registry=registry, goal_id=goal_id,
            project_override=project_override, state_file_override=state_file_override)
        if args.coordination_shadow_command == "rollback":
            projection, source_snapshot = {}, {"state_path": str(state_path)}
        else:
            projection, source_snapshot = build_runtime_shadow_source_snapshot(goal=goal,
                runtime_root=runtime_root, state_path=state_path, registry_path=resolved_registry)
        projection_version = _projection_version(projection)
        projected_todos = projection.get("todos")
        projected_leases = projection.get("leases")
        inspection = {"status": "not_evaluated"}
        if args.coordination_shadow_command != "rollback":
            # Registration, disabled shadow and cold import do not consume this
            # reader. Load it only inside the selected action's error boundary.
            from ..control_plane.coordination import local_authority_shadow_readback as observation

            inspection = observation.inspect_coordination_runtime_shadow(
                goal=goal,
                runtime_root=runtime_root,
                goal_id=args.goal_id,
                projection=projection,
                source_snapshot=source_snapshot,
            )
        payload: dict[str, object] = {
            "ok": inspection.get("status") != "failed",
            "schema_version": "loopx_coordination_shadow_admin_v0",
            "action": args.coordination_shadow_command,
            "goal_id": args.goal_id,
            "executed": False,
            "configuration": {
                "enabled": config.enabled,
                "provider": config.provider,
                "reason_code": config.reason_code,
            },
            "source_version": f"legacy-projection:{projection_version}",
            "projection_summary": {
                "todo_count": len(projected_todos)
                if isinstance(projected_todos, list)
                else 0,
                "lease_count": len(projected_leases)
                if isinstance(projected_leases, list)
                else 0,
            },
            "inspection": inspection,
            "decision_read_from_shadow": False,
        }
        if args.coordination_shadow_command == "bootstrap" and args.execute:
            from ..control_plane.coordination import runtime_shadow as shadow

            from ..control_plane.coordination.shadow_management import read_shadow_management_state
            management = read_shadow_management_state(runtime_root, args.goal_id)
            if management is not None and management["status"] in {"bootstrapping", "active"}:
                operation_id = str(management["operation"]["operation_id"])
            else:
                predecessor = management["operation"]["operation_id"] if management and management["status"] == "inactive" else "initial"
                operation_digest = _projection_version({"predecessor": predecessor, "projection": projection,
                    "source_snapshot": source_snapshot, "runtime_root": str(runtime_root)})
                operation_id = f"shadow-bootstrap:{args.goal_id}:{operation_digest}"
            with shadow_goal_scope(registry_path, goal_id=args.goal_id) as scope:
                goal = scope.goal
                bootstrap = shadow.bootstrap_coordination_runtime_shadow(
                    goal=goal,
                    runtime_root=runtime_root,
                    goal_id=args.goal_id,
                    operation_id=operation_id,
                    source_version=str(payload["source_version"]),
                    projection=projection,
                    source_snapshot=source_snapshot,
                    goal_ref=scope.goal_ref,
                )
            payload["executed"] = True
            payload["bootstrap"] = bootstrap
            if bootstrap.get("status") in {"applied", "replayed", "recovered"}:
                payload["inspection"] = observation.inspect_coordination_runtime_shadow(
                    goal=goal,
                    runtime_root=runtime_root,
                    goal_id=args.goal_id,
                    projection=projection,
                    source_snapshot=source_snapshot,
                )
            final_inspection = payload["inspection"]
            payload["ok"] = bool(
                bootstrap.get("status") in {"applied", "replayed", "recovered"}
                and isinstance(final_inspection, dict)
                and final_inspection.get("status") == "matched"
            )
        if args.coordination_shadow_command == "qualify":
            qualification = observation.qualify_coordination_runtime_shadow(
                goal=goal,
                runtime_root=runtime_root,
                goal_id=args.goal_id,
                projection=projection,
                source_snapshot=source_snapshot,
                minimum_operations=args.minimum_operations,
                required_event_kinds=args.require_event_kind,
            )
            payload["qualification"] = qualification
            payload["ok"] = qualification.get("status") == "qualified"
        if args.coordination_shadow_command == "read-candidate":
            read_candidate = observation.read_coordination_runtime_shadow_todo_candidate(
                goal=goal,
                runtime_root=runtime_root,
                goal_id=args.goal_id,
                todo_id=args.todo_id,
                projection=projection,
                source_snapshot=source_snapshot,
            )
            payload["read_candidate"] = read_candidate
            payload["ok"] = bool(
                read_candidate.get("status") == "matched"
                and read_candidate.get("read_candidate_qualified") is True
                and read_candidate.get("decision_read_from_shadow") is False
            )
        if args.coordination_shadow_command == "promote":
            from ..control_plane.coordination import runtime_shadow as shadow

            # A saved plan owns qualification policy, so the flag defaults to
            # `None`; normalize it only for the freshly reviewed path.
            minimum_operations = args.minimum_operations if args.minimum_operations is not None else 3
            if reviewed_plan is not None:
                promotion = execute_reviewed_coordination_promotion(
                    reviewed_plan=reviewed_plan, runtime_root=runtime_root, goal_id=args.goal_id,
                    action="apply", execute=bool(args.execute),
                    projection=projection, source_snapshot=source_snapshot,
                )
            else:
                registered_agents = registered_agent_ids_for_goal(goal)
                handoff_strategy = args.handoff_mode_migration or "preserve"
                operation_digest = _projection_version(
                    {
                        "goal_id": args.goal_id,
                        "projection": projection,
                        "minimum_operations": minimum_operations,
                        "required_event_kinds": args.require_event_kind,
                        "handoff_mode_migration": handoff_strategy,
                        "registered_agents": registered_agents,
                    }
                )
                promotion = shadow.review_local_coordination_authority_promotion(
                    goal=goal,
                    runtime_root=runtime_root,
                    goal_id=args.goal_id,
                    operation_id=f"promote:{args.goal_id}:{operation_digest}",
                    projection=projection,
                    source_snapshot=source_snapshot,
                    minimum_operations=minimum_operations,
                    required_event_kinds=args.require_event_kind,
                    handoff_mode_migration=handoff_strategy,
                    registered_agents=registered_agents,
                    execute=bool(args.execute),
                )
            payload["executed"] = promotion.get("executed") is True
            payload["promotion"] = promotion
            payload["ok"] = promotion.get("status") in {
                "preview_ready", "applied", "replayed", "recovered",
            }
        if args.coordination_shadow_command == "rollback":
            provider_revision = getattr(args, "provider_revision", None)
            pending_bootstrap = getattr(args, "bootstrap_operation_id", None)
            payload["expected_provider_revision"] = provider_revision
            payload["expected_bootstrap_operation_id"] = pending_bootstrap
            if args.execute:
                from ..control_plane.coordination import runtime_shadow as shadow

                rollback = shadow.rollback_coordination_runtime_shadow(
                    goal=goal, runtime_root=runtime_root, goal_id=args.goal_id,
                    operation_id=f"shadow-rollback:{args.goal_id}:{provider_revision or pending_bootstrap}",
                    expected_provider_revision=provider_revision,
                    expected_bootstrap_operation_id=pending_bootstrap,
                    projection=projection, source_snapshot=source_snapshot,
                )
                payload["executed"] = True
                payload["rollback"] = rollback
                payload["ok"] = rollback.get("status") in {"applied", "replayed", "recovered"}
    except Exception as exc:
        payload = {
            "ok": False,
            "schema_version": "loopx_coordination_shadow_admin_v0",
            "action": getattr(args, "coordination_shadow_command", None),
            "goal_id": getattr(args, "goal_id", None),
            "executed": False,
            "error": str(exc),
            "error_code": exc.__class__.__name__,
            "decision_read_from_shadow": False,
        }
    print_payload(payload, output_format(args), _render)
    return 0 if payload.get("ok") else 1
