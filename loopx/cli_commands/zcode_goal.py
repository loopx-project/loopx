from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any, Callable

from ..hosts.zcode_goal_mode.bridge import ZCODE_GOAL_ACTIONS, zcode_goal_operation
from ..paths import resolve_runtime_root, validate_goal_id_path_segment


AddFormat = Callable[[argparse.ArgumentParser], None]
PrintPayload = Callable[[dict[str, Any], str, Callable[[dict[str, Any]], str]], None]
OutputFormat = Callable[[argparse.Namespace], str]


def _expand_non_empty_path(value: object, flag: str) -> Path:
    text = str(value)
    if not text.strip():
        raise ValueError(f"{flag} must be a non-empty path")
    try:
        return Path(text).expanduser()
    except RuntimeError as exc:
        raise ValueError(f"{flag} home directory could not be resolved") from exc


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


def _validate_runtime_root(
    args: argparse.Namespace,
    *,
    registry_path: Path,
) -> str | None:
    runtime_root_arg = getattr(args, "runtime_root", None)
    if runtime_root_arg is not None:
        if not str(runtime_root_arg).strip():
            raise ValueError("--runtime-root must be a non-empty path")
        try:
            resolved = resolve_runtime_root(
                {}, runtime_root_arg, registry_path=registry_path
            )
        except RuntimeError as exc:
            raise ValueError(
                "--runtime-root home directory could not be resolved"
            ) from exc
        _require_directory_candidate(resolved, "--runtime-root")
        return str(resolved)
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
    return None


def _validate_model_selection(
    args: argparse.Namespace, *, action: str
) -> dict[str, Any] | None:
    if not any(
        value is not None
        for value in (args.provider_id, args.model_id, args.reasoning_level)
    ):
        return None
    if action != "select_model":
        raise ValueError("Model flags are supported only by select-model.")
    if args.provider_id is not None and not str(args.provider_id).strip():
        raise ValueError("--provider-id must not be empty")
    if args.model_id is not None and not str(args.model_id).strip():
        raise ValueError("--model-id must not be empty")
    model_selection: dict[str, Any] = {
        "providerId": args.provider_id,
        "modelId": args.model_id,
    }
    if args.reasoning_level is not None:
        if not str(args.reasoning_level).strip():
            raise ValueError("--reasoning-level must not be empty")
        model_selection["options"] = {"reasoningLevel": args.reasoning_level}
    return model_selection


def register_zcode_goal_command(subparsers: argparse._SubParsersAction[argparse.ArgumentParser], add_format: AddFormat) -> None:
    parser = subparsers.add_parser("zcode-goal", help="Explicitly bind and operate one managed ZCode CLI native Goal session.")
    add_format(parser)
    parser.add_argument("action", choices=(*ZCODE_GOAL_ACTIONS, "select-model"))
    parser.add_argument("--goal-id", required=True)
    parser.add_argument("--agent-id", required=True)
    parser.add_argument("--project", help="Assert the canonical Goal project directory.")
    parser.add_argument("--provider-id", help="Existing ZCode provider id for select-model.")
    parser.add_argument("--model-id", help="Existing ZCode model id for select-model.")
    parser.add_argument("--reasoning-level", help="Existing model reasoning level for select-model.")
    parser.add_argument("--zcode-cli", help="ZCode executable or JS bundle; accepted only for bind. Desktop attachment is unsupported.")


def render_zcode_goal_markdown(payload: dict[str, Any]) -> str:
    native = payload.get("native") or {}
    lines = ["# LoopX ZCode native Goal", "", f"- ok: `{payload.get('ok')}`", f"- available: `{payload.get('available', False)}`"]
    for key in ("goal_id", "agent_id", "identity_scope"):
        if payload.get(key):
            lines.append(f"- {key}: `{payload[key]}`")
    if payload.get("error") or payload.get("reason"):
        lines.append(str(payload.get("error") or payload.get("reason")))
    if native:
        lines.extend([f"- native status: `{native.get('status')}`", f"- running: `{native.get('running')}`", f"- session: `{native.get('session_id')}`"])
    if isinstance(native.get("selected_model"), dict):
        selection = native["selected_model"]
        lines.append(f"- selected model: `{selection.get('providerId')}/{selection.get('modelId')}`")
    if payload.get("actions"):
        lines.append("- available actions: " + ", ".join(payload["actions"]))
    return "\n".join(lines)


def handle_zcode_goal_command(args: argparse.Namespace, *, registry_path: Path, print_payload: PrintPayload, output_format: OutputFormat) -> int:
    try:
        raw_registry = getattr(args, "registry", None)
        if raw_registry is not None and not str(raw_registry).strip():
            raise ValueError("--registry must be a non-empty path")
        goal_id = validate_goal_id_path_segment(args.goal_id)
        if not str(args.agent_id).strip():
            raise ValueError("--agent-id must not be empty")
        action = "select_model" if args.action == "select-model" else args.action
        model_selection = _validate_model_selection(args, action=action)
        validated_runtime_root = _validate_runtime_root(
            args, registry_path=registry_path
        )
        project: str | None = None
        if args.project is not None:
            project = str(
                _require_directory_candidate(
                    _expand_non_empty_path(args.project, "--project"),
                    "--project",
                )
            )
        cli_path: str | None = None
        if args.zcode_cli is not None:
            if action != "bind":
                raise ValueError(
                    "ZCode CLI selection is supported only by an explicit bind operation."
                )
            cli_path = str(_expand_non_empty_path(args.zcode_cli, "--zcode-cli"))
        payload = zcode_goal_operation(
            action=action, registry_path=registry_path, goal_id=goal_id, agent_id=args.agent_id,
            project=project, cli_path=cli_path, runtime_root=validated_runtime_root, model_selection=model_selection,
        )
    except (ValueError, OSError, RuntimeError) as exc:
        payload = {"ok": False, "error": str(exc), "error_code": getattr(exc, "code", "invalid_zcode_goal_request")}
    print_payload(payload, output_format(args), render_zcode_goal_markdown)
    return 0 if payload.get("ok") else 1
