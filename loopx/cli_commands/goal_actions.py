from __future__ import annotations

import argparse
from collections.abc import Callable
import json
from pathlib import Path

from ..control_plane.goals.operator_actions import (
    GOAL_ACTION_CATALOG_SCHEMA_VERSION,
    build_goal_action_catalog,
    render_goal_action_catalog_markdown,
)
from ..paths import resolve_runtime_root, validate_goal_id_path_segment


PrintPayload = Callable[
    [dict[str, object], str, Callable[[dict[str, object]], str]],
    None,
]


def _require_directory_candidate(path: Path, label: str) -> Path:
    if path.is_symlink() and not path.exists():
        raise ValueError(f"{label} must not be a broken symbolic link")
    if path.exists() and not path.is_dir():
        raise ValueError(f"{label} must be a directory path, not a regular file")
    for parent in path.parents:
        if parent.is_symlink() and not parent.exists():
            raise ValueError(f"{label} must not traverse a broken symbolic link")
        if parent.exists():
            if not parent.is_dir():
                raise ValueError(
                    f"{label} parent must be a directory path, not a regular file"
                )
            break
    return path


def validate_goal_operator_cli_inputs(
    args: argparse.Namespace,
    *,
    registry_path: Path,
) -> tuple[str, str | None]:
    raw_registry = getattr(args, "registry", None)
    if raw_registry is not None and not str(raw_registry).strip():
        raise ValueError("--registry must be a non-empty path")
    goal_id = validate_goal_id_path_segment(args.goal_id)
    runtime_root_arg = getattr(args, "runtime_root", None)
    if runtime_root_arg is not None:
        if not str(runtime_root_arg).strip():
            raise ValueError("--runtime-root must be a non-empty path")
        try:
            resolved_root = resolve_runtime_root(
                {}, runtime_root_arg, registry_path=registry_path
            )
        except RuntimeError as exc:
            raise ValueError(
                "--runtime-root home directory could not be resolved"
            ) from exc
        _require_directory_candidate(resolved_root, "--runtime-root")
        return goal_id, str(resolved_root)
    if registry_path.is_file():
        try:
            decoded = json.loads(registry_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            decoded = None
        if isinstance(decoded, dict) and decoded.get("common_runtime_root") is not None:
            raw_common = decoded["common_runtime_root"]
            if not isinstance(raw_common, str) or not raw_common.strip():
                raise ValueError(
                    "registry common_runtime_root must be a non-empty string"
                )
            try:
                resolved_common = resolve_runtime_root(
                    {"common_runtime_root": raw_common},
                    None,
                    registry_path=registry_path,
                )
            except RuntimeError as exc:
                raise ValueError(
                    "registry common_runtime_root home directory could not be resolved"
                ) from exc
            _require_directory_candidate(
                resolved_common, "registry common_runtime_root"
            )
    return goal_id, None


def register_goal_actions_command(
    subparsers: argparse._SubParsersAction[argparse.ArgumentParser],
) -> None:
    parser = subparsers.add_parser(
        "goal-actions",
        help="List fresh typed owner actions for one Goal.",
    )
    parser.add_argument(
        "--goal-id", required=True, help="Goal id present in the active registry."
    )


def handle_goal_actions_command(
    args: argparse.Namespace,
    *,
    registry_path: Path,
    print_payload: PrintPayload,
) -> int:
    try:
        goal_id, runtime_root_override = validate_goal_operator_cli_inputs(
            args, registry_path=registry_path
        )
        payload = build_goal_action_catalog(
            registry_path=registry_path,
            goal_id=goal_id,
            runtime_root_override=runtime_root_override,
        )
    except Exception as exc:
        payload = {
            "ok": False,
            "schema_version": GOAL_ACTION_CATALOG_SCHEMA_VERSION,
            "goal_id": args.goal_id,
            "actions": [],
            "error": str(exc),
        }
    print_payload(payload, args.format, render_goal_action_catalog_markdown)
    return 0 if payload.get("ok") else 1
