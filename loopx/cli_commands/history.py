from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

_LAZY_HISTORY_EXPORTS = {
    "archive_goal_runtime_logs": (
        "loopx.control_plane.runtime.log_cold_archive",
        "archive_goal_runtime_logs",
    ),
    "build_trajectory_hygiene_summary": (
        "loopx.control_plane.runtime.trajectory_hygiene",
        "build_trajectory_hygiene_summary",
    ),
    "collect_history": ("loopx.history", "collect_history"),
    "has_cold_archive_manifest": (
        "loopx.control_plane.runtime.log_cold_archive",
        "has_cold_archive_manifest",
    ),
    "inspect_index_duplicates": ("loopx.history", "inspect_index_duplicates"),
    "load_registry": ("loopx.history", "load_registry"),
    "repair_index_duplicates": ("loopx.history", "repair_index_duplicates"),
    "rebuild_index_artifact_collisions": (
        "loopx.history",
        "rebuild_index_artifact_collisions",
    ),
    "render_history_markdown": ("loopx.history", "render_history_markdown"),
    "render_index_duplicate_inspection_markdown": (
        "loopx.history",
        "render_index_duplicate_inspection_markdown",
    ),
    "render_index_duplicate_repair_markdown": (
        "loopx.history",
        "render_index_duplicate_repair_markdown",
    ),
    "render_index_collision_rebuild_markdown": (
        "loopx.history",
        "render_index_collision_rebuild_markdown",
    ),
    "render_log_cold_archive_markdown": (
        "loopx.presentation.renderers.run_history",
        "render_log_cold_archive_markdown",
    ),
    "resolve_runtime_root": ("loopx.paths", "resolve_runtime_root"),
    "run_index_archive_dir": (
        "loopx.control_plane.runtime.log_cold_archive",
        "run_index_archive_dir",
    ),
    "validate_goal_id_path_segment": ("loopx.paths", "validate_goal_id_path_segment"),
    "render_trajectory_hygiene_markdown": (
        "loopx.presentation.renderers.trajectory_hygiene_markdown",
        "render_trajectory_hygiene_markdown",
    ),
}


def _lazy_export(name: str) -> Any:
    existing = globals().get(name)
    if existing is not None:
        return existing
    target = _LAZY_HISTORY_EXPORTS.get(name)
    if target is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    from importlib import import_module

    module_name, attr_name = target
    value = getattr(import_module(module_name), attr_name)
    globals()[name] = value
    return value


def __getattr__(name: str) -> Any:
    return _lazy_export(name)


def __dir__() -> list[str]:
    return sorted(set(globals()) | set(_LAZY_HISTORY_EXPORTS))

PrintPayload = Callable[
    [dict[str, object], str, Callable[[dict[str, object]], str]],
    None,
]


def register_history_command(subparsers: argparse._SubParsersAction) -> None:
    history_parser = subparsers.add_parser(
        "history",
        help="Read compact run history from the shared runtime root.",
    )
    history_parser.add_argument(
        "history_action",
        nargs="?",
        choices=[
            "inspect-index-duplicates",
            "repair-index-duplicates",
            "rebuild-index-collisions",
            "trajectory-hygiene",
            "archive-logs",
        ],
        help=(
            "Inspect duplicate run-index identities; repair safe duplicate index rows; "
            "rebuild reviewed artifact collisions without deleting events; "
            "audit compact-history trajectory hygiene; "
            "or cold-archive aged rows from runs/index.jsonl and rollout-event-log.jsonl."
        ),
    )
    history_parser.add_argument("--goal-id", help="Only show one goal.")
    history_parser.add_argument("--limit", type=int, default=10)
    history_parser.add_argument("--since", help="Include runs at or after this ISO timestamp (UTC when no offset is given).")
    history_parser.add_argument("--until", help="Include runs before this ISO timestamp; filter before --limit (UTC when no offset is given).")
    history_parser.add_argument("--agent-id", help="Scope compact history to one Agent.")
    history_parser.add_argument("--evidence-ref", help="Read the exact public-safe evidence reference supplied by replan_context.")
    history_parser.add_argument(
        "--include-archives",
        action="store_true",
        help="Include verified cold-archived segments when reading history or resolving --evidence-ref.",
    )
    history_parser.add_argument(
        "--target",
        choices=["both", "runs", "rollout"],
        default="both",
        help="For archive-logs, choose which runtime JSONL log(s) to cold-archive (default: both).",
    )
    history_parser.add_argument(
        "--retain-days",
        type=float,
        default=7.0,
        help="For archive-logs, minimum active window age in days (always floored at goal quota window_hours + 1h).",
    )
    history_parser.add_argument(
        "--retain-min-records",
        type=int,
        default=None,
        help="For archive-logs, minimum newest records retained in each active log.",
    )
    history_parser.add_argument(
        "--review-plan-json",
        help=(
            "For rebuild-index-collisions --execute, a JSON review plan emitted by the dry-run. "
            "Use '-' to read stdin."
        ),
    )
    history_parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Preview append without writing. This is the default.",
    )
    history_parser.add_argument(
        "--execute",
        action="store_true",
        help="Append or repair. Without this flag, history write actions are dry-run previews.",
    )


def _validated_optional_goal_id(goal_id: str | None) -> str | None:
    if goal_id is None:
        return None
    return str(_lazy_export("validate_goal_id_path_segment")(goal_id))


def handle_history_command(
    args: argparse.Namespace,
    *,
    registry_path: Path,
    runtime_root_arg: str | None,
    print_payload: PrintPayload,
) -> int:
    build_trajectory_hygiene_summary = _lazy_export("build_trajectory_hygiene_summary")
    collect_history = _lazy_export("collect_history")
    inspect_index_duplicates = _lazy_export("inspect_index_duplicates")
    load_registry = _lazy_export("load_registry")
    repair_index_duplicates = _lazy_export("repair_index_duplicates")
    rebuild_index_artifact_collisions = _lazy_export(
        "rebuild_index_artifact_collisions"
    )
    render_history_markdown = _lazy_export("render_history_markdown")
    render_index_duplicate_inspection_markdown = _lazy_export(
        "render_index_duplicate_inspection_markdown"
    )
    render_index_duplicate_repair_markdown = _lazy_export(
        "render_index_duplicate_repair_markdown"
    )
    render_index_collision_rebuild_markdown = _lazy_export(
        "render_index_collision_rebuild_markdown"
    )
    resolve_runtime_root = _lazy_export("resolve_runtime_root")
    validate_goal_id_path_segment = _lazy_export("validate_goal_id_path_segment")
    render_trajectory_hygiene_markdown = _lazy_export(
        "render_trajectory_hygiene_markdown"
    )
    if (args.since is not None or args.until is not None) and (args.history_action or args.evidence_ref is not None):
        print_payload({"ok": False, "error": "--since/--until cannot be combined with a history action or --evidence-ref"},
                      args.format, render_history_markdown)
        return 1
    agent_id: str | None = None
    if args.agent_id is not None:
        agent_id = args.agent_id.strip()
        if not agent_id:
            print_payload({"ok": False, "error": "--agent-id must not be blank"},
                          args.format, render_history_markdown)
            return 1
    if agent_id and (args.goal_id is None or not args.goal_id.strip() or args.history_action):
        print_payload({"ok": False, "error": "--agent-id requires --goal-id without a history action"},
                      args.format, render_history_markdown)
        return 1
    if args.evidence_ref is not None:
        from ..control_plane.work_items.replan_context_codec import project_replan_context

        try:
            evidence_ref = args.evidence_ref.strip()
            if not evidence_ref:
                raise ValueError("--evidence-ref must not be blank")
            if args.goal_id is None or not args.goal_id.strip() or not agent_id or args.history_action:
                raise ValueError("--evidence-ref requires --goal-id and --agent-id without a history action")
            required_goal_id = validate_goal_id_path_segment(args.goal_id)
            registry = load_registry(registry_path)
            runtime_root = resolve_runtime_root(registry, runtime_root_arg, registry_path=registry_path)
            include_archives = bool(getattr(args, "include_archives", False))
            history = collect_history(
                registry_path=registry_path, runtime_root=runtime_root, goal_id=required_goal_id,
                agent_lane_id=agent_id, limit=max(0, args.limit), include_archives=include_archives,
            )
            try:
                payload = project_replan_context(
                    goal_id=required_goal_id, agent_id=agent_id,
                    runs=(), evidence_ref=evidence_ref,
                    source_status={
                        "run_history": history, "registry": str(registry_path),
                        "runtime_root": str(runtime_root), "include_archives": include_archives,
                    },
                )
            except ValueError:
                index_path = runtime_root / "goals" / required_goal_id / "runs" / "index.jsonl"
                if include_archives or not _lazy_export("has_cold_archive_manifest")(
                    _lazy_export("run_index_archive_dir")(index_path)
                ):
                    raise
                archived_history = collect_history(
                    registry_path=registry_path, runtime_root=runtime_root, goal_id=required_goal_id,
                    agent_lane_id=agent_id, limit=max(0, args.limit), include_archives=True,
                )
                payload = project_replan_context(
                    goal_id=required_goal_id, agent_id=agent_id,
                    runs=(), evidence_ref=evidence_ref,
                    source_status={
                        "run_history": archived_history, "registry": str(registry_path),
                        "runtime_root": str(runtime_root), "include_archives": True,
                    },
                )
        except Exception as exc:
            payload = {"ok": False, "error": str(exc)}
        print_payload(payload, args.format, lambda value: json.dumps(value, ensure_ascii=False, indent=2))
        return 0 if payload.get("ok") else 1
    resolved_runtime_root: Path | None = None
    if args.history_action == "trajectory-hygiene":
        try:
            if args.goal_id is None or not args.goal_id.strip():
                raise ValueError("history trajectory-hygiene requires --goal-id")
            required_goal_id = validate_goal_id_path_segment(args.goal_id)
            registry = load_registry(registry_path)
            resolved_runtime_root = resolve_runtime_root(
                registry,
                runtime_root_arg,
                registry_path=registry_path,
            )
            history = collect_history(
                registry_path=registry_path,
                runtime_root=resolved_runtime_root,
                goal_id=required_goal_id,
                limit=max(0, args.limit),
            )
            payload = build_trajectory_hygiene_summary(history)
            payload["registry"] = str(registry_path)
            payload["runtime_root"] = str(resolved_runtime_root)
        except Exception as exc:
            payload = {
                "ok": False,
                "registry": str(registry_path),
                "runtime_root": (
                    str(resolved_runtime_root)
                    if resolved_runtime_root is not None
                    else runtime_root_arg
                ),
                "goal_filter": args.goal_id,
                "error": str(exc),
            }
        print_payload(payload, args.format, render_trajectory_hygiene_markdown)
        return 0 if payload.get("ok") else 1

    if args.history_action == "inspect-index-duplicates":
        try:
            normalized_goal_id = _validated_optional_goal_id(args.goal_id)
            loaded_registry = load_registry(registry_path)
            resolved_runtime_root = resolve_runtime_root(
                loaded_registry,
                runtime_root_arg,
                registry_path=registry_path,
            )
            payload = inspect_index_duplicates(
                registry_path=registry_path,
                runtime_root_override=str(resolved_runtime_root),
                goal_id=normalized_goal_id,
                limit=args.limit,
                registry=loaded_registry,
            )
        except Exception as exc:
            payload = {
                "ok": False,
                "registry": str(registry_path),
                "runtime_root": (
                    str(resolved_runtime_root)
                    if resolved_runtime_root is not None
                    else runtime_root_arg
                ),
                "goal_filter": args.goal_id,
                "error": str(exc),
            }
        print_payload(payload, args.format, render_index_duplicate_inspection_markdown)
        return 0 if payload.get("ok") else 1

    if args.history_action == "repair-index-duplicates":
        try:
            normalized_goal_id = _validated_optional_goal_id(args.goal_id)
            loaded_registry = load_registry(registry_path)
            resolved_runtime_root = resolve_runtime_root(
                loaded_registry,
                runtime_root_arg,
                registry_path=registry_path,
            )
            payload = repair_index_duplicates(
                registry_path=registry_path,
                runtime_root_override=str(resolved_runtime_root),
                goal_id=normalized_goal_id,
                limit=args.limit,
                execute=bool(args.execute),
                registry=loaded_registry,
            )
        except Exception as exc:
            payload = {
                "ok": False,
                "dry_run": not bool(args.execute),
                "registry": str(registry_path),
                "runtime_root": (
                    str(resolved_runtime_root)
                    if resolved_runtime_root is not None
                    else runtime_root_arg
                ),
                "goal_filter": args.goal_id,
                "error": str(exc),
            }
        print_payload(payload, args.format, render_index_duplicate_repair_markdown)
        return 0 if payload.get("ok") else 1

    if args.history_action == "rebuild-index-collisions":
        try:
            if args.dry_run and args.execute:
                raise ValueError(
                    "history rebuild-index-collisions accepts either --dry-run or --execute, not both"
                )
            normalized_goal_id = _validated_optional_goal_id(args.goal_id)
            loaded_registry = load_registry(registry_path)
            resolved_runtime_root = resolve_runtime_root(
                loaded_registry,
                runtime_root_arg,
                registry_path=registry_path,
            )
            reviewed_plan = None
            if args.review_plan_json:
                raw_plan = (
                    sys.stdin.read()
                    if args.review_plan_json == "-"
                    else Path(args.review_plan_json)
                    .expanduser()
                    .read_text(encoding="utf-8")
                )
                reviewed_plan = json.loads(raw_plan)
                if not isinstance(reviewed_plan, dict):
                    raise ValueError("--review-plan-json must contain a JSON object")
            payload = rebuild_index_artifact_collisions(
                registry_path=registry_path,
                runtime_root_override=str(resolved_runtime_root),
                goal_id=normalized_goal_id,
                limit=args.limit,
                reviewed_plan=reviewed_plan,
                execute=bool(args.execute),
                registry=loaded_registry,
            )
        except Exception as exc:
            payload = {
                "ok": False,
                "dry_run": not bool(args.execute),
                "registry": str(registry_path),
                "runtime_root": (
                    str(resolved_runtime_root)
                    if resolved_runtime_root is not None
                    else runtime_root_arg
                ),
                "goal_filter": args.goal_id,
                "error": str(exc),
            }
        print_payload(payload, args.format, render_index_collision_rebuild_markdown)
        return 0 if payload.get("ok") else 1

    if args.history_action == "archive-logs":
        archive_goal_runtime_logs = _lazy_export("archive_goal_runtime_logs")
        render_log_cold_archive_markdown = _lazy_export("render_log_cold_archive_markdown")
        try:
            if args.dry_run and args.execute:
                raise ValueError(
                    "history archive-logs accepts either --dry-run or --execute, not both"
                )
            normalized_goal_id = _validated_optional_goal_id(args.goal_id)
            loaded_registry = load_registry(registry_path)
            resolved_runtime_root = resolve_runtime_root(
                loaded_registry,
                runtime_root_arg,
                registry_path=registry_path,
            )
            payload = archive_goal_runtime_logs(
                registry_path=registry_path,
                runtime_root_override=str(resolved_runtime_root),
                goal_id=normalized_goal_id,
                target=str(getattr(args, "target", "both")),
                retain_days=float(getattr(args, "retain_days", 7.0)),
                retain_min_records=getattr(args, "retain_min_records", None),
                execute=bool(args.execute),
                registry=loaded_registry,
            )
        except Exception as exc:
            payload = {
                "ok": False,
                "dry_run": not bool(args.execute),
                "registry": str(registry_path),
                "runtime_root": (
                    str(resolved_runtime_root)
                    if resolved_runtime_root is not None
                    else runtime_root_arg
                ),
                "goal_filter": args.goal_id,
                "error": str(exc),
            }
        print_payload(payload, args.format, render_log_cold_archive_markdown)
        return 0 if payload.get("ok") else 1

    try:
        normalized_goal_id = _validated_optional_goal_id(args.goal_id)
        registry = load_registry(registry_path)
        resolved_runtime_root = resolve_runtime_root(
            registry,
            runtime_root_arg,
            registry_path=registry_path,
        )
        payload = collect_history(
            registry_path=registry_path,
            runtime_root=resolved_runtime_root,
            goal_id=normalized_goal_id,
            limit=max(0, args.limit),
            agent_lane_id=agent_id,
            scoped_agent_id=agent_id,
            since=args.since,
            until=args.until,
            # This display shows what remains readable and reports the quota as
            # unreadable; no projection or export is built from it.
            tolerate_undecodable=True,
            include_archives=bool(getattr(args, "include_archives", False)),
        )
        if agent_id:
            # Scope every row-bearing history surface, including retained
            # semantic references. The global quota metadata stays goal-wide.
            def scoped(rows):
                return [row for row in rows if row.get("agent_id") == agent_id][:max(0, args.limit)]

            payload["runs"] = scoped(payload["runs"])
            for goal in payload["goals"]:
                goal["latest_runs"] = scoped(goal["latest_runs"])
                latest = goal.get("latest_status_run")
                if latest and latest.get("agent_id") != agent_id:
                    goal["latest_status_run"] = None
                semantic = goal["semantic_history"]
                semantic["agents"] = scoped(semantic["agents"])
                semantic["active_blocked_retry_runs"] = scoped(semantic["active_blocked_retry_runs"])
                correction = semantic.get("latest_owner_correction_run")
                if correction and correction.get("agent_id") != agent_id:
                    del semantic["latest_owner_correction_run"]
    except Exception as exc:
        payload = {
            "ok": False,
            "registry": str(registry_path),
            "runtime_root": (
                str(resolved_runtime_root)
                if resolved_runtime_root is not None
                else runtime_root_arg
            ),
            "goal_filter": args.goal_id,
            "error": str(exc),
        }
    print_payload(payload, args.format, render_history_markdown)
    return 0 if payload.get("ok") else 1
