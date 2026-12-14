from __future__ import annotations

import argparse
from collections.abc import Callable
import json
from pathlib import Path

from ..bootstrap import (
    DEFAULT_DOMAIN,
    DEFAULT_OBJECTIVE,
    bootstrap_project,
    derive_goal_display_name,
    render_bootstrap_markdown,
)
from ..control_plane.runtime.effect_client_errors import node_probe_diagnostic_fields
from ..paths import registry_project_root, validate_goal_id_path_segment
PrintPayload = Callable[
    [dict[str, object], str, Callable[[dict[str, object]], str]],
    None,
]


def register_bootstrap_connect_command(
    subparsers: argparse._SubParsersAction[argparse.ArgumentParser],
) -> None:
    bootstrap_parser = subparsers.add_parser(
        "bootstrap",
        aliases=["connect"],
        help="Create or connect a project-local registry and active goal state.",
    )
    bootstrap_parser.add_argument("--project", default=".", help="Project directory to connect.")
    bootstrap_parser.add_argument("--goal-id", help="Stable goal id. Defaults to <project-name>-goal.")
    bootstrap_parser.add_argument(
        "--fork-goal",
        help="Create a new forked goal id instead of reusing an existing global goal route.",
    )
    bootstrap_parser.add_argument("--objective", default=DEFAULT_OBJECTIVE, help="Initial goal objective.")
    bootstrap_parser.add_argument(
        "--display-name",
        help=(
            "Public display title for the goal. When omitted, a public-safe title is "
            "derived from the objective; the project name remains the fallback."
        ),
    )
    bootstrap_parser.add_argument("--domain", default=DEFAULT_DOMAIN, help="Goal domain label.")
    bootstrap_parser.add_argument("--role", choices=["controller", "subagent"], default="controller")
    bootstrap_parser.add_argument("--parent-goal-id", help="Parent goal id when --role subagent.")
    bootstrap_parser.add_argument("--state-file", help="Active goal state path, relative to project unless absolute.")
    bootstrap_parser.add_argument("--goal-doc", help="Primary goal document path, relative to project unless absolute.")
    bootstrap_parser.add_argument("--adapter-kind", default="generic_project_goal_v0")
    bootstrap_parser.add_argument("--adapter-status", default="connected")
    bootstrap_parser.add_argument("--next-probe", help="Optional project-specific pre-tick command.")
    bootstrap_parser.add_argument(
        "--spawn-allowed",
        action="store_true",
        help="Declare that this controller may spawn child agents.",
    )
    bootstrap_parser.add_argument("--max-children", type=int, default=3)
    bootstrap_parser.add_argument(
        "--allowed-domain",
        action="append",
        default=[],
        help="Allowed child work domain. Repeatable.",
    )
    bootstrap_parser.add_argument(
        "--write-scope",
        action="append",
        default=[],
        help="Allowed write scope such as docs/**. Repeatable.",
    )
    bootstrap_parser.add_argument(
        "--claim-ttl-minutes",
        type=int,
        default=30,
        help=argparse.SUPPRESS,
    )
    bootstrap_parser.add_argument(
        "--fine-grained",
        action="store_true",
        help=(
            "Persist one-small-checkpoint-per-turn execution with evidence-driven "
            "replanning after each completed Todo."
        ),
    )
    bootstrap_parser.add_argument(
        "--execution-minimum-scale",
        default=None,
        help="Minimum delivery scale after repeated small follow-through.",
    )
    bootstrap_parser.add_argument(
        "--execution-must-include",
        action="append",
        default=[],
        help="Required delivery component. Repeatable; defaults to artifact, validation, and state writeback.",
    )
    bootstrap_parser.add_argument(
        "--execution-small-streak-threshold",
        type=int,
        default=None,
        help="Repeated small-scale streak that triggers the delivery contract.",
    )
    bootstrap_parser.add_argument(
        "--execution-outcome-marker",
        action="append",
        default=[],
        help="Classification substring that counts as primary outcome/evidence progress. Repeatable.",
    )
    bootstrap_parser.add_argument(
        "--execution-surface-only-hint",
        action="append",
        default=[],
        help="Classification substring that counts as surface-only progress unless an outcome marker is present. Repeatable.",
    )
    bootstrap_parser.add_argument(
        "--execution-surface-streak-threshold",
        type=int,
        default=None,
        help="Surface-progress streak that triggers the outcome-floor contract.",
    )
    bootstrap_parser.add_argument(
        "--execution-outcome-must-advance",
        action="append",
        default=[],
        help="Outcome/evidence floor label that future delivery must advance. Repeatable.",
    )
    bootstrap_parser.add_argument("--force", action="store_true", help="Replace existing goal entry or state file.")
    bootstrap_parser.add_argument(
        "--preserve-todos",
        action="store_true",
        help="With --force, preserve the existing active state file instead of replacing its todos.",
    )
    bootstrap_parser.add_argument(
        "--replace-state",
        action="store_true",
        help=(
            "Allow replacing an existing global route for the same goal id. "
            "Writes a global registry backup before changing the route."
        ),
    )
    bootstrap_parser.add_argument("--dry-run", action="store_true", help="Show planned writes without changing files.")
    bootstrap_parser.add_argument(
        "--no-global-sync",
        action="store_true",
        help="Do not merge this project registry into the shared global registry.",
    )


def _expand_non_blank_path(raw_value: object, *, option_name: str) -> Path:
    text = str(raw_value)
    if not text.strip():
        raise ValueError(f"{option_name} must be a non-empty path")
    try:
        return Path(text).expanduser()
    except RuntimeError as exc:
        raise ValueError(f"invalid {option_name} path: {exc}") from exc


def _require_non_blank_text(raw_value: object, *, option_name: str) -> str:
    text = str(raw_value)
    if not text.strip():
        raise ValueError(f"{option_name} must be non-empty")
    return text


def _require_directory_candidate(path: Path, *, label: str) -> Path:
    if path.is_symlink() and not path.exists():
        raise ValueError(f"{label} is a broken symlink: {path}")
    if path.exists() and not path.is_dir():
        raise ValueError(f"{label} must be a directory path, not a file: {path}")
    for ancestor in path.parents:
        if ancestor.is_symlink() and not ancestor.is_dir():
            raise ValueError(f"{label} has an invalid symlink ancestor: {ancestor}")
        if ancestor.exists() and not ancestor.is_dir():
            raise ValueError(f"{label} has a non-directory ancestor: {ancestor}")
    return path


def _require_file_candidate(path: Path, *, label: str) -> Path:
    if path.is_symlink() and not path.exists():
        raise ValueError(f"{label} is a broken symlink: {path}")
    if path.is_dir():
        raise ValueError(f"{label} must be a file path, not a directory: {path}")
    for ancestor in path.parents:
        if ancestor.is_symlink() and not ancestor.is_dir():
            raise ValueError(f"{label} has an invalid symlink ancestor: {ancestor}")
        if ancestor.exists() and not ancestor.is_dir():
            raise ValueError(f"{label} has a non-directory ancestor: {ancestor}")
    return path


def handle_bootstrap_connect_command(
    args: argparse.Namespace,
    *,
    registry_path: Path,
    print_payload: PrintPayload,
) -> int | None:
    if args.command not in {"bootstrap", "connect"}:
        return None
    try:
        project_path = _expand_non_blank_path(args.project, option_name="--project")
        _require_directory_candidate(project_path, label="--project")
        resolved_project = project_path.resolve()

        raw_registry = getattr(args, "registry", None)
        if raw_registry is not None:
            effective_registry = _expand_non_blank_path(
                raw_registry, option_name="--registry"
            )
        else:
            effective_registry = registry_path
        resolved_registry = (
            effective_registry
            if effective_registry.is_absolute()
            else resolved_project / effective_registry
        )
        _require_file_candidate(
            resolved_registry,
            label="--registry" if raw_registry is not None else "registry path",
        )

        runtime_root: Path | None = None
        if args.runtime_root is not None:
            runtime_root = _expand_non_blank_path(
                args.runtime_root, option_name="--runtime-root"
            )
            anchored_runtime = (
                runtime_root
                if runtime_root.is_absolute()
                else registry_project_root(resolved_registry) / runtime_root
            )
            _require_directory_candidate(anchored_runtime, label="--runtime-root")
        elif resolved_registry.is_file():
            registry_data = json.loads(resolved_registry.read_text(encoding="utf-8"))
            if not isinstance(registry_data, dict):
                raise ValueError(
                    f"registry must contain a JSON object: {resolved_registry}"
                )
            if (
                "common_runtime_root" in registry_data
                and registry_data["common_runtime_root"] is not None
            ):
                raw_common = registry_data["common_runtime_root"]
                if not isinstance(raw_common, str) or not raw_common.strip():
                    raise ValueError(
                        "registry common_runtime_root must be a non-empty string path"
                    )
                expanded_common = _expand_non_blank_path(
                    raw_common, option_name="common_runtime_root"
                )
                anchored_common = (
                    expanded_common
                    if expanded_common.is_absolute()
                    else registry_project_root(resolved_registry) / expanded_common
                )
                _require_directory_candidate(
                    anchored_common, label="common_runtime_root"
                )

        state_file: Path | None = None
        if args.state_file is not None:
            state_file = _expand_non_blank_path(
                args.state_file, option_name="--state-file"
            )
            resolved_state = (
                state_file if state_file.is_absolute() else resolved_project / state_file
            )
            _require_file_candidate(resolved_state, label="--state-file")

        goal_doc: Path | None = None
        if args.goal_doc is not None:
            goal_doc = _expand_non_blank_path(
                args.goal_doc, option_name="--goal-doc"
            )
            resolved_goal_doc = (
                goal_doc if goal_doc.is_absolute() else resolved_project / goal_doc
            )
            _require_file_candidate(resolved_goal_doc, label="--goal-doc")

        validated_goal_id = (
            validate_goal_id_path_segment(str(args.goal_id))
            if args.goal_id is not None
            else None
        )
        validated_fork_goal = (
            validate_goal_id_path_segment(str(args.fork_goal))
            if args.fork_goal is not None
            else None
        )
        if (
            validated_fork_goal is not None
            and validated_goal_id is not None
            and validated_fork_goal != validated_goal_id
        ):
            raise ValueError("--fork-goal cannot be combined with a different --goal-id")
        goal_id = validated_fork_goal or validated_goal_id

        parent_goal_id = (
            validate_goal_id_path_segment(str(args.parent_goal_id))
            if args.parent_goal_id is not None
            else None
        )
        objective = _require_non_blank_text(args.objective, option_name="--objective")
        display_name = (
            _require_non_blank_text(args.display_name, option_name="--display-name")
            if args.display_name is not None
            else derive_goal_display_name(objective)
        )
        domain = _require_non_blank_text(args.domain, option_name="--domain")
        adapter_kind = _require_non_blank_text(
            args.adapter_kind, option_name="--adapter-kind"
        )
        adapter_status = _require_non_blank_text(
            args.adapter_status, option_name="--adapter-status"
        )
        next_probe = (
            _require_non_blank_text(args.next_probe, option_name="--next-probe")
            if args.next_probe is not None
            else None
        )
        if args.max_children < 0:
            raise ValueError("--max-children must be non-negative")

        payload = bootstrap_project(
            project=project_path,
            registry_path=effective_registry,
            runtime_root=runtime_root,
            goal_id=goal_id,
            objective=objective,
            display_name=display_name,
            domain=domain,
            role=args.role,
            parent_goal_id=parent_goal_id,
            state_file=state_file,
            goal_doc=goal_doc,
            adapter_kind=adapter_kind,
            adapter_status=adapter_status,
            next_probe=next_probe,
            spawn_allowed=args.spawn_allowed,
            max_children=args.max_children,
            allowed_domains=args.allowed_domain,
            write_scope=args.write_scope,
            execution_minimum_scale=args.execution_minimum_scale,
            execution_must_include=args.execution_must_include or None,
            execution_small_streak_threshold=args.execution_small_streak_threshold,
            execution_outcome_markers=args.execution_outcome_marker or None,
            execution_surface_only_hints=args.execution_surface_only_hint or None,
            execution_surface_streak_threshold=args.execution_surface_streak_threshold,
            execution_outcome_must_advance=args.execution_outcome_must_advance or None,
            execution_turn_granularity=("fine" if bool(args.fine_grained) else None),
            preserve_todos=bool(args.preserve_todos),
            force=args.force,
            dry_run=args.dry_run,
            sync_global=not bool(args.no_global_sync),
            allow_global_route_replacement=bool(args.replace_state),
        )
    except Exception as exc:
        error_code = getattr(exc, "code", None)
        extra_payload = getattr(exc, "payload", {})
        payload = {
            "ok": False,
            "registry": str(registry_path),
            "error": str(exc),
            **(
                {"error_code": error_code, **(extra_payload if isinstance(extra_payload, dict) else {})}
                if isinstance(error_code, str)
                else {}
            ),
            **node_probe_diagnostic_fields(exc),
        }
    print_payload(payload, args.format, render_bootstrap_markdown)
    return 0 if payload.get("ok") else 1
