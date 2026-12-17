"""CLI transport for the existing content-ops composition owner."""
from __future__ import annotations

import argparse
import json
import stat
from collections.abc import Callable
from pathlib import Path
from typing import Any

from .media import MediaWorkspace
from .generation import GenerationWorkspace
from .images import ImageWorkspace
from ...paths import default_registry_path, effective_runtime_root


MAX_PLAN_BYTES = 256 * 1024


def _expand_path(raw: str, *, flag: str) -> Path:
    if not isinstance(raw, str) or not raw.strip() or "\0" in raw:
        raise ValueError(f"{flag} must be a non-empty path without NUL")
    try:
        return Path(raw).expanduser()
    except RuntimeError as exc:
        raise ValueError(f"invalid {flag}: could not expand user home directory") from exc


def _load_plan_json(raw: str, *, label: str) -> dict[str, Any]:
    path = _expand_path(raw, flag="--plan-json")
    try:
        lstat_res = path.lstat()
    except FileNotFoundError as exc:
        raise ValueError("--plan-json does not exist") from exc
    except NotADirectoryError as exc:
        raise ValueError("--plan-json has a non-directory parent") from exc
    except OSError as exc:
        raise ValueError("--plan-json is not accessible") from exc
    if stat.S_ISLNK(lstat_res.st_mode):
        try:
            target_stat = path.stat()
        except FileNotFoundError as exc:
            raise ValueError("--plan-json is a broken symlink") from exc
        except OSError as exc:
            raise ValueError("--plan-json could not be resolved") from exc
    else:
        target_stat = lstat_res
    if stat.S_ISDIR(target_stat.st_mode):
        raise ValueError("--plan-json must be a file, not a directory")
    if not stat.S_ISREG(target_stat.st_mode):
        raise ValueError("--plan-json must be a regular file")
    try:
        with path.open("rb") as source:
            data = source.read(MAX_PLAN_BYTES + 1)
    except OSError as exc:
        raise ValueError("--plan-json could not be read") from exc
    if len(data) > MAX_PLAN_BYTES:
        raise ValueError(f"{label} exceeds 256 KiB")
    try:
        payload = json.loads(data.decode("utf-8-sig"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ValueError("--plan-json must contain valid UTF-8 JSON") from exc
    if not isinstance(payload, dict):
        raise ValueError("--plan-json must contain a JSON object")
    return payload


def _resolve_source_directory(raw: str) -> Path:
    path = _expand_path(raw, flag="--source-directory")
    try:
        lstat_res = path.lstat()
    except FileNotFoundError as exc:
        raise ValueError("--source-directory does not exist") from exc
    except NotADirectoryError as exc:
        raise ValueError("--source-directory has a non-directory parent") from exc
    except OSError as exc:
        raise ValueError("--source-directory is not accessible") from exc
    if stat.S_ISLNK(lstat_res.st_mode):
        try:
            target_stat = path.stat()
        except FileNotFoundError as exc:
            raise ValueError("--source-directory is a broken symlink") from exc
        except OSError as exc:
            raise ValueError("--source-directory could not be resolved") from exc
    else:
        target_stat = lstat_res
    if not stat.S_ISDIR(target_stat.st_mode):
        raise ValueError("--source-directory must be a directory")
    return path


def _require_non_blank(value: object, *, flag: str) -> str:
    if not isinstance(value, str) or not value.strip() or "\0" in value:
        raise ValueError(f"{flag} must be non-empty text without NUL")
    return value


def register_media_commands(
    subparsers: argparse._SubParsersAction[argparse.ArgumentParser],
    add_format: Callable[[argparse.ArgumentParser], None],
) -> None:
    parser = subparsers.add_parser("media", help="Prepare and render a private, source-bound local video.")
    parser.add_argument("operation", choices=("prepare", "render", "inspect", "list", "cancel"))
    parser.add_argument("--goal-id", required=True)
    parser.add_argument("--plan-json", help="Agent-prepared composition plan; at most 256 KiB.")
    parser.add_argument("--source-directory", help="Explicit read scope for digest-bound local assets.")
    parser.add_argument("--composition-id")
    parser.add_argument("--expected-revision", type=int)
    add_format(parser)
    generation = subparsers.add_parser("generation", help="Prepare, submit, check and collect bounded cloud footage. Submission incurs provider usage.")
    generation.add_argument("operation", choices=("prepare", "submit", "check", "collect", "cancel", "inspect", "list"))
    generation.add_argument("--goal-id", required=True)
    generation.add_argument("--plan-json")
    generation.add_argument("--source-directory")
    generation.add_argument("--generation-id")
    generation.add_argument("--expected-revision", type=int)
    add_format(generation)

    image = subparsers.add_parser("image", help="Prepare and generate one reference-bound image; paid submission is never repeated.")
    image.add_argument("operation", choices=("prepare", "submit", "collect", "inspect", "list"))
    image.add_argument("--goal-id", required=True)
    image.add_argument("--plan-json")
    image.add_argument("--source-directory")
    image.add_argument("--image-id")
    image.add_argument("--expected-revision", type=int)
    add_format(image)


def handle_media_command(args: argparse.Namespace) -> dict[str, Any]:
    goal_id = _require_non_blank(args.goal_id, flag="--goal-id")
    registry = (
        _expand_path(args.registry, flag="--registry")
        if args.registry is not None
        else default_registry_path()
    )
    runtime_root_arg = (
        str(_expand_path(args.runtime_root, flag="--runtime-root"))
        if args.runtime_root is not None
        else None
    )
    workspace = MediaWorkspace(registry_path=registry, goal_id=goal_id,
                               runtime_root=effective_runtime_root(registry, runtime_root_arg))
    if args.content_ops_command == "image":
        images = ImageWorkspace(workspace)
        if args.operation == "list":
            return images.list()
        if args.operation == "prepare":
            if args.plan_json is None or args.source_directory is None:
                raise ValueError("prepare requires --plan-json and --source-directory")
            return images.prepare(
                _load_plan_json(args.plan_json, label="Image intent"),
                source_directory=_resolve_source_directory(args.source_directory),
                image_id=args.image_id,
            )
        if not args.image_id or not str(args.image_id).strip():
            raise ValueError("Select an image intent")
        if args.operation == "inspect":
            return images.inspect(args.image_id)
        if args.expected_revision is None:
            raise ValueError("Read the current --expected-revision first")
        return images.operate(args.image_id, args.operation, expected_revision=args.expected_revision)
    if args.content_ops_command == "generation":
        work = GenerationWorkspace(workspace)
        if args.operation == "list":
            return work.list()
        if args.operation == "prepare":
            if args.plan_json is None or args.source_directory is None:
                raise ValueError("prepare requires --plan-json and --source-directory")
            return work.prepare(
                _load_plan_json(args.plan_json, label="Footage plan"),
                source_directory=_resolve_source_directory(args.source_directory),
                generation_id=args.generation_id,
            )
        if not args.generation_id or not str(args.generation_id).strip():
            raise ValueError("Select an existing footage intent")
        if args.operation == "inspect":
            return work.inspect(args.generation_id)
        if args.expected_revision is None:
            raise ValueError("Read the current --expected-revision first")
        return work.operate(args.generation_id, args.operation, expected_revision=args.expected_revision)
    if args.operation == "list":
        return workspace.list()
    if args.operation == "prepare":
        if args.plan_json is None or args.source_directory is None:
            raise ValueError("prepare requires --plan-json and --source-directory")
        return workspace.prepare(
            _load_plan_json(args.plan_json, label="Composition plan"),
            source_directory=_resolve_source_directory(args.source_directory),
            composition_id=args.composition_id,
            expected_revision=args.expected_revision,
        )
    if not args.composition_id or not str(args.composition_id).strip():
        raise ValueError("Select an existing composition")
    if args.operation == "inspect":
        return workspace.inspect(args.composition_id)
    if args.expected_revision is None:
        raise ValueError("Read the current --expected-revision first")
    if args.operation == "render":
        return workspace.render(args.composition_id, expected_revision=args.expected_revision)
    return workspace.cancel(args.composition_id, expected_revision=args.expected_revision)
